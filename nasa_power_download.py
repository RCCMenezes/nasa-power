"""
Descarrega dados climáticos diários da NASA POWER para qualquer país.

Para cada área (país, regiões ou municípios) e cada variável cria um CSV, um
gráfico PNG, um gráfico interativo HTML e um relatório PDF.

Uso:
    python nasa_power_download.py --country PRT --start 2000 --end 2025
    python nasa_power_download.py --country PRT --start 2024 --end 2024 --niveis ADM0 --vars T2M PRECTOT
"""

import os
import sys
import re
import time
import pickle
import shutil
import signal
import logging
import argparse
import tempfile
import traceback
from collections import Counter
from datetime import datetime

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import pandas as pd
import geopandas as gpd
import matplotlib
matplotlib.use("Agg")  # backend sem GUI para modo batch
import matplotlib.pyplot as plt
import pycountry
from tqdm import tqdm
from fpdf import FPDF
import plotly.graph_objects as go

from formatacao import fmt_data, fmt_num, formatar_eixos, limpar_sem_dados, soma_exata

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Descrições das variáveis
# ---------------------------------------------------------------------------
VARIABLE_DESCRIPTIONS = {
    "T2M":                      "Temperatura média a 2m (°C)",
    "T2M_MAX":                  "Temperatura máxima a 2m (°C)",
    "T2M_MIN":                  "Temperatura mínima a 2m (°C)",
    "PRECTOT":                  "Precipitação total (mm/dia)",
    "RH2M":                     "Humidade relativa a 2m (%)",
    "WS10M":                    "Velocidade do vento a 10m (m/s)",
    "WD10M":                    "Direção do vento a 10m (graus)",
    "WS2M":                     "Velocidade do vento a 2m (m/s)",
    "WD2M":                     "Direção do vento a 2m (graus)",
    "U2M":                      "Componente zonal do vento a 2m (m/s)",
    "V2M":                      "Componente meridional do vento a 2m (m/s)",
    "ALLSKY_SFC_SW_DWN":        "Radiação solar de onda curta (MJ/m²/dia)",
}

ALL_VARIABLES  = list(VARIABLE_DESCRIPTIONS.keys())
DEFAULT_NIVEIS = ["ADM0", "ADM1", "ADM2"]

# ---------------------------------------------------------------------------
# Estado global de execução
# ---------------------------------------------------------------------------
STATE = {
    "running":            False,
    "stop_requested":     False,
    "completed_normally": False,
}


def _handle_sigint(sig, frame):
    """Captura Ctrl+C e solicita paragem limpa."""
    logger.warning("\n⚠️  Ctrl+C detetado. A terminar após guardar checkpoint...")
    STATE["stop_requested"] = True


signal.signal(signal.SIGINT, _handle_sigint)

# ---------------------------------------------------------------------------
# Checkpoint — um ficheiro por nível administrativo
# ---------------------------------------------------------------------------

def _ckpt_path(base: str, nivel: str) -> str:
    """Devolve o caminho do ficheiro de checkpoint para um dado nível."""
    root, ext = os.path.splitext(base)
    return f"{root}_{nivel}{ext}"


def salvar_checkpoint(dados: dict, ckpt_file: str):
    try:
        with open(ckpt_file, "wb") as f:
            pickle.dump(dados, f)
        logger.debug(f"💾 Checkpoint guardado: {ckpt_file}")
    except Exception as e:
        logger.error(f"❌ Erro ao guardar checkpoint '{ckpt_file}': {e}")


def carregar_checkpoint(ckpt_file: str) -> dict | None:
    try:
        if os.path.exists(ckpt_file):
            with open(ckpt_file, "rb") as f:
                dados = pickle.load(f)
            logger.info(f"🔄 Checkpoint carregado: {ckpt_file}")
            return dados
        return None
    except Exception as e:
        logger.error(f"❌ Erro ao carregar checkpoint '{ckpt_file}': {e}")
        return None


def limpar_checkpoint(ckpt_file: str):
    try:
        if os.path.exists(ckpt_file):
            os.remove(ckpt_file)
            logger.info(f"🗑️  Checkpoint removido: {ckpt_file}")
    except Exception as e:
        logger.error(f"❌ Erro ao remover checkpoint '{ckpt_file}': {e}")

# ---------------------------------------------------------------------------
# Geoboundaries / shapefile
# ---------------------------------------------------------------------------

def obter_centroide_pais(country_iso: str) -> tuple[float, float]:
    """
    Coordenadas do país: restcountries e, se falhar, o centro do mapa geoBoundaries.
    Se ambos falharem dá erro, para nunca descarregar dados do ponto (0, 0).
    """
    try:
        r = requests.get(
            f"https://restcountries.com/v3.1/alpha/{country_iso}", timeout=10
        )
        if r.status_code == 200:
            data = r.json()
            if data and len(data[0].get("latlng", [])) == 2:
                lat, lon = data[0]["latlng"]
                return lat, lon
    except Exception as e:
        logger.warning(f"restcountries falhou para {country_iso}: {e}")

    try:
        r = requests.get(
            f"https://www.geoboundaries.org/api/current/gbOpen/{country_iso}/ADM0/",
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
        url = data.get("simplifiedGeometryGeoJSON") or data["gjDownloadURL"]
        mapa = requests.get(url, timeout=120)
        mapa.raise_for_status()
        gdf = gpd.GeoDataFrame.from_features(mapa.json()["features"], crs="EPSG:4326")
        centro = gdf.geometry.iloc[0].centroid
        return centro.y, centro.x
    except Exception as e:
        raise RuntimeError(
            f"Não foi possível obter as coordenadas de {country_iso}: {e}"
        ) from e


def criar_gdf_pais(country_iso: str, country_name: str):
    from shapely.geometry import Point
    lat, lon = obter_centroide_pais(country_iso)
    return gpd.GeoDataFrame(
        {"name": [country_name], "shapeName": [country_name],
         "geometry": [Point(lon, lat)]},
        crs="EPSG:4326",
    )


def baixar_shapefile(country_iso: str, nivel_adm: str, output_dir: str):
    country_name = next(
        (c.name for c in pycountry.countries if c.alpha_3 == country_iso),
        country_iso,
    )

    if nivel_adm == "ADM0":
        gdf = criar_gdf_pais(country_iso, country_name)
        return gdf, f"Centroide do país para {country_name}"

    try:
        url = f"https://www.geoboundaries.org/api/current/gbOpen/{country_iso}/{nivel_adm}/"
        r = requests.get(url, timeout=30)
        if r.status_code == 200:
            data = r.json()
            shapefile_url = data.get("gjDownloadURL") or data.get("staticDownloadLink")
            if shapefile_url:
                r2 = requests.get(shapefile_url, timeout=120)
                if r2.status_code == 200:
                    pais_dir = os.path.join(output_dir, country_iso, nivel_adm)
                    os.makedirs(pais_dir, exist_ok=True)
                    geojson_path = os.path.join(pais_dir, f"{country_iso}_{nivel_adm}.geojson")
                    with open(geojson_path, "wb") as f:
                        f.write(r2.content)
                    gdf = gpd.read_file(geojson_path)
                    for col in ["name", "shapeName"]:
                        if col in gdf.columns and gdf[col].dtype == object:
                            try:
                                gdf[col] = gdf[col].apply(
                                    lambda x: x.encode("latin1").decode("utf-8")
                                    if isinstance(x, str) else x
                                )
                            except Exception:
                                pass
                    return gdf, f"Shapefile {nivel_adm} carregado — {len(gdf)} áreas"
    except Exception as e:
        logger.error(f"Erro ao descarregar shapefile {nivel_adm}: {e}")

    gdf = criar_gdf_pais(country_iso, country_name)
    return gdf, f"Shapefile {nivel_adm} indisponível — a usar centroide do país"

# ---------------------------------------------------------------------------
# Geração de gráficos
# ---------------------------------------------------------------------------

def gerar_grafico(df: pd.DataFrame, var: str, area: str, save_path: str) -> bool:
    try:
        color_map = {
            "T2M": "red", "T2M_MAX": "darkred", "T2M_MIN": "lightcoral",
            "PRECTOT": "blue", "RH2M": "green",
            "WS": "purple", "WD": "purple", "U2M": "cyan", "V2M": "cyan",
            "ALLSKY": "orange",
        }
        color = next((v for k, v in color_map.items() if k in var), "gray")

        fig, ax = plt.subplots(figsize=(12, 5))
        ax.plot(df["date"], df["value"], color=color, linewidth=1)
        formatar_eixos(ax)
        if "T2M" in var:
            ax.axhline(y=0, color="blue", linestyle="--", alpha=0.5, label="0 °C")

        desc = VARIABLE_DESCRIPTIONS.get(var, var)
        ax.set_title(f"{desc} — {area}")
        ax.set_xlabel("Data")
        ax.set_ylabel(var)
        ax.grid(True, alpha=0.3)
        n = df["value"].count()
        vmin, vmax = df["value"].min(), df["value"].max()
        ax.annotate(
            f"N={fmt_num(n)}  |  min={fmt_num(vmin)}  max={fmt_num(vmax)}",
            xy=(0.02, 0.96), xycoords="axes fraction",
            bbox=dict(boxstyle="round,pad=0.3", fc="white", ec="gray", alpha=0.8),
            fontsize=9,
        )
        fig.tight_layout()
        fig.savefig(save_path, dpi=100, bbox_inches="tight")
        plt.close(fig)
        return True
    except Exception as e:
        logger.error(f"Erro ao gerar gráfico: {e}")
        return False


def gerar_grafico_plotly(df: pd.DataFrame, var: str, area: str, save_path: str) -> bool:
    try:
        color_map = {
            "T2M": "red", "T2M_MAX": "darkred", "T2M_MIN": "lightcoral",
            "PRECTOT": "blue", "RH2M": "green",
            "WS": "purple", "WD": "purple", "U2M": "cyan", "V2M": "cyan",
            "ALLSKY": "orange",
        }
        color = next((v for k, v in color_map.items() if k in var), "gray")

        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=df["date"], y=df["value"],
            mode="lines", name="Dados",
            line=dict(color=color, width=1.5),
            hovertemplate="%{x|%d/%m/%Y}<br>%{y}<extra></extra>",
        ))
        df["rolling_mean"] = df["value"].rolling(window=7).mean()
        fig.add_trace(go.Scatter(
            x=df["date"], y=df["rolling_mean"],
            mode="lines", name="Média móvel 7 dias",
            line=dict(color="black", dash="dash"),
            hovertemplate="%{x|%d/%m/%Y}<br>%{y}<extra></extra>",
        ))
        if "T2M" in var:
            fig.add_hline(y=0, line_dash="dot", line_color="blue",
                          annotation_text="0 °C")
        desc = VARIABLE_DESCRIPTIONS.get(var, var)
        fig.update_layout(
            title=f"{desc} — {area}",
            xaxis_title="Data", yaxis_title=var,
            template="plotly_white", hovermode="x unified",
            separators=",.", xaxis_hoverformat="%d/%m/%Y",
            legend=dict(orientation="h", yanchor="bottom", y=1.02,
                        xanchor="right", x=1),
        )
        fig.write_html(save_path, include_plotlyjs="cdn", full_html=True)
        return True
    except Exception as e:
        logger.error(f"Erro ao gerar gráfico Plotly: {e}")
        return False

# ---------------------------------------------------------------------------
# Relatório PDF
# ---------------------------------------------------------------------------

def gerar_relatorio_pdf(
    var: str, area: str, df: pd.DataFrame,
    png_path: str | None, relatorios_dir: str | None,
    save_path: str,
) -> bool:
    try:
        stats  = df["value"].describe()
        inicio = fmt_data(df["date"].min())
        fim    = fmt_data(df["date"].max())
        desc   = VARIABLE_DESCRIPTIONS.get(var, var)

        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()

        pdf.set_font("Arial", "B", 14)
        pdf.cell(0, 10, f"Relatorio Climatico - {var}", ln=True, align="C")
        pdf.set_font("Arial", "", 11)
        pdf.ln(3)
        pdf.cell(0, 8, f"Variavel: {desc}", ln=True)
        pdf.cell(0, 8, f"Area: {area}", ln=True)
        pdf.cell(0, 8, f"Periodo: {inicio} a {fim}", ln=True)
        pdf.ln(3)
        pdf.set_font("Arial", "B", 12)
        pdf.cell(0, 8, "Resumo Estatistico:", ln=True)
        pdf.set_font("Arial", "", 11)
        for stat, value in stats.items():
            pdf.cell(0, 7, f"  {stat.capitalize()}: {fmt_num(value)}", ln=True)
        pdf.cell(0, 7, f"  Soma total: {fmt_num(soma_exata(df['value']))}", ln=True)

        tmp_dir = tempfile.mkdtemp()

        # Dispersão temporal
        disp_path = os.path.join(tmp_dir, "dispersao.png")
        try:
            fig1, ax1 = plt.subplots(figsize=(10, 4))
            ax1.scatter(df["date"], df["value"], s=5, color="teal", alpha=0.6)
            ax1.set_title("Dispersão Temporal")
            ax1.set_xlabel("Data"); ax1.set_ylabel("Valor")
            formatar_eixos(ax1)
            fig1.tight_layout(); fig1.savefig(disp_path, dpi=100)
            plt.close(fig1)
        except Exception:
            disp_path = None

        # Boxplot
        box_path = os.path.join(tmp_dir, "boxplot.png")
        try:
            fig2, ax2 = plt.subplots(figsize=(5, 4))
            ax2.boxplot(df["value"].dropna(), vert=True)
            ax2.set_title("Boxplot")
            formatar_eixos(ax2, datas=False)
            fig2.tight_layout(); fig2.savefig(box_path, dpi=100)
            plt.close(fig2)
        except Exception:
            box_path = None

        if png_path and os.path.exists(png_path):
            pdf.ln(5)
            pdf.set_font("Arial", "B", 12)
            pdf.cell(0, 8, "Grafico Temporal:", ln=True)
            pdf.image(png_path, x=10, y=pdf.get_y() + 3, w=190)
            pdf.ln(85)

        for titulo_sec, path in [("Dispersao Temporal", disp_path),
                                  ("Boxplot", box_path)]:
            if path and os.path.exists(path):
                pdf.add_page()
                pdf.set_font("Arial", "B", 12)
                pdf.cell(0, 10, titulo_sec, ln=True)
                pdf.image(path, x=10, y=25, w=190)

        if relatorios_dir:
            md_path = os.path.join(relatorios_dir, f"relatorio_{var}.md")
            if os.path.exists(md_path):
                try:
                    with open(md_path, "r", encoding="utf-8") as f:
                        conteudo = f.read()
                    conteudo_latin1 = conteudo.encode("latin-1", "replace").decode("latin-1")
                    pdf.add_page()
                    pdf.set_font("Arial", "B", 14)
                    pdf.cell(0, 10, "Relatorio Contextual da Variavel", ln=True, align="C")
                    pdf.ln(3)
                    pdf.set_font("Arial", "", 9)
                    pdf.multi_cell(0, 5, conteudo_latin1)
                except Exception as e:
                    logger.warning(f"⚠️ Relatório contextual não incluído: {e}")

        pdf.output(save_path)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return True
    except Exception as e:
        logger.error(f"❌ Erro ao gerar PDF: {e}\n{traceback.format_exc()}")
        return False

# ---------------------------------------------------------------------------
# Processamento de um nível administrativo
# ---------------------------------------------------------------------------

def nomes_das_areas(gdf) -> list[str]:
    """
    Nome de cada área, válido como nome de pasta. Áreas com o mesmo nome (ex.: os
    dois municípios de Lagoa) levam as coordenadas, para não partilharem a pasta.
    """
    nomes = []
    for idx, (_, area) in enumerate(gdf.iterrows()):
        nome = str(area.get("shapeName", area.get("name", f"Area_{idx}"))).strip()
        nome = re.sub(r'[\n\t\r]', ' ', nome)
        nomes.append(re.sub(r'[\\/*?<>|:"]', "_", nome).strip())

    # O Windows não distingue maiúsculas de minúsculas nos nomes das pastas
    contagem = Counter(n.casefold() for n in nomes)
    centros = [g.centroid for g in gdf.geometry]
    return [
        f"{n} ({c.y:.4f}, {c.x:.4f})" if contagem[n.casefold()] > 1 else n
        for n, c in zip(nomes, centros)
    ]


def processar_nivel(
    gdf,
    nivel_adm:         str,
    selected_variables: list[str],
    start_year:         int,
    end_year:           int,
    output_dir:         str,
    country_iso:        str,
    relatorios_dir:     str | None,
    ckpt_file:          str,
    max_api_retries:    int = 3,
) -> list[dict]:
    """
    Processa todas as áreas e variáveis de um nível administrativo.
    Guarda checkpoint após cada variável e retoma automaticamente se
    o checkpoint existir.
    """
    nivel_dir = os.path.join(output_dir, country_iso, nivel_adm)
    os.makedirs(nivel_dir, exist_ok=True)

    # Carregar estado do checkpoint (se existir)
    ckpt = carregar_checkpoint(ckpt_file) or {}
    areas_processadas: set  = ckpt.get("areas_processadas", set())
    vars_por_area:     dict = ckpt.get("vars_por_area", {})
    results:           list = ckpt.get("results", [])

    total      = len(gdf) * len(selected_variables)
    concluidos = sum(len(v) for v in vars_por_area.values())

    logger.info(
        f"  ▶️  {nivel_adm}: {len(gdf)} áreas × {len(selected_variables)} variáveis"
        f" = {total} combinações"
        + (f" | {concluidos} já concluídas" if concluidos else "")
    )

    pbar = tqdm(total=total, initial=concluidos, unit="var",
                desc=f"  {nivel_adm}", dynamic_ncols=True, leave=True)

    # Sessão HTTP para reuso de TCP connections
    session = requests.Session()
    retry_strategy = Retry(
        total=max_api_retries,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )
    adapter = HTTPAdapter(pool_connections=20, pool_maxsize=20, max_retries=retry_strategy)
    session.mount('http://', adapter)
    session.mount('https://', adapter)

    nomes = nomes_das_areas(gdf)

    try:
        for nome_area, (_, area) in zip(nomes, gdf.iterrows()):
            if STATE["stop_requested"]:
                break

            if nome_area not in vars_por_area:
                vars_por_area[nome_area] = set()

            vars_to_fetch = [v for v in selected_variables if v not in vars_por_area[nome_area]]

            if not vars_to_fetch:
                # Se todas as variáveis da área já foram feitas, garantir que área está nas processadas
                if nome_area not in areas_processadas:
                    areas_processadas.add(nome_area)
                    salvar_checkpoint(
                        {"areas_processadas": areas_processadas,
                         "vars_por_area": vars_por_area,
                         "results": results},
                        ckpt_file,
                    )
                continue

            area_dir = os.path.join(nivel_dir, nome_area)
            os.makedirs(area_dir, exist_ok=True)

            centroid  = area.geometry.centroid
            lon, lat  = centroid.x, centroid.y

            # Agrupar até 20 variáveis por pedido à API (limite da NASA POWER)
            chunk_size = 20
            var_chunks = [vars_to_fetch[i:i + chunk_size] for i in range(0, len(vars_to_fetch), chunk_size)]

            for chunk in var_chunks:
                if STATE["stop_requested"]:
                    break

                registros_por_var = {v: [] for v in chunk}
                anos_falhados = []

                for ano in range(start_year, end_year + 1):
                    if STATE["stop_requested"]:
                        break

                    var_param = ",".join(chunk)
                    url = (
                        f"https://power.larc.nasa.gov/api/temporal/daily/point?"
                        f"parameters={var_param}&community=AG"
                        f"&longitude={lon}&latitude={lat}"
                        f"&start={ano}0101&end={ano}1231&format=JSON"
                    )

                    try:
                        r = session.get(url, timeout=60)
                        if r.status_code == 200:
                            data = r.json()
                            
                            # Previne paragens se a API mudar subitamente a estrutura da resposta
                            props = data.get("properties", {})
                            if not isinstance(props, dict): props = {}
                            params_data = props.get("parameter", {})
                            if not isinstance(params_data, dict): params_data = {}
                            
                            for var in chunk:
                                valores = params_data.get(var)
                                # Se a variável mudar ligeiramente de nome na resposta (ex: PRECTOT -> PRECTOTCORR)
                                if not valores:
                                    for k, v in params_data.items():
                                        if k.startswith(var):
                                            valores = v
                                            break
                                            
                                # Se variável não veio na resposta, é ignorada
                                if not valores or not isinstance(valores, dict):
                                    # logger.warning(f"    ⚠️ {var} sem dados para {nome_area}/{ano}")
                                    pass
                                else:
                                    for data_str, valor in valores.items():
                                        registros_por_var[var].append({
                                            "date":      data_str,
                                            "value":     valor,
                                            "variable":  var,
                                            "area":      nome_area,
                                            "latitude":  lat,
                                            "longitude": lon,
                                            "year":      ano,
                                            "country":   country_iso,
                                        })
                        else:
                            anos_falhados.append(ano)
                            logger.warning(
                                f"    ⚠️ HTTP {r.status_code} — {chunk}/{ano} "
                            )
                    except requests.exceptions.RequestException as e:
                        anos_falhados.append(ano)
                        logger.warning(
                            f"    ⚠️ Falha na Ligação: {nome_area}/{ano}: {e}"
                        )
                        salvar_checkpoint(
                            {"areas_processadas": areas_processadas,
                             "vars_por_area": vars_por_area,
                             "results": results},
                            ckpt_file,
                        )

                if STATE["stop_requested"]:
                    break

                # Com anos em falta não grava nada: a área fica por fazer para o --resume
                if anos_falhados:
                    logger.warning(
                        f"    ⚠️ {nome_area} incompleta, anos em falta: {anos_falhados}"
                    )
                    continue

                # Processar as respostas guardadas após iterar por todos os anos
                for var in chunk:
                    if STATE["stop_requested"]:
                        break

                    pbar.set_postfix_str(f"{nome_area} / {var}", refresh=True)
                    registros = registros_por_var[var]
                    
                    if registros:
                        df_var = pd.DataFrame(registros)
                        
                        # Converter as datas de uma só vez
                        df_var["date"] = pd.to_datetime(df_var["date"], format="%Y%m%d", errors="coerce")
                        df_var = df_var.dropna(subset=["date"])
                        df_var["value"] = limpar_sem_dados(df_var["value"])

                        if not df_var.empty:
                            csv_path = os.path.join(area_dir, f"{var}_{start_year}_{end_year}.csv")
                            df_var.to_csv(csv_path, index=False, encoding="utf-8-sig")

                            png_path = os.path.join(area_dir, f"{var}_{start_year}_{end_year}.png")
                            if not gerar_grafico(df_var, var, nome_area, png_path):
                                png_path = None

                            html_path = os.path.join(
                                area_dir, f"{var}_{start_year}_{end_year}_interativo.html"
                            )
                            if not gerar_grafico_plotly(df_var, var, nome_area, html_path):
                                html_path = None

                            pdf_path = os.path.join(
                                area_dir, f"{var}_{start_year}_{end_year}_relatorio.pdf"
                            )
                            if not gerar_relatorio_pdf(
                                var, nome_area, df_var, png_path, relatorios_dir, pdf_path
                            ):
                                pdf_path = None

                            results.append({
                                "nivel":    nivel_adm,
                                "area":     nome_area,
                                "variable": var,
                                "csv":      csv_path,
                                "png":      png_path,
                                "html":     html_path,
                                "pdf":      pdf_path,
                                "registros": len(df_var),
                            })
                    else:
                        logger.warning(f"    ⚠️ Sem registos finais: {nome_area} / {var}")

                    # Independentemente do sucesso, marca como processado
                    vars_por_area[nome_area].add(var)
                    salvar_checkpoint(
                        {"areas_processadas": areas_processadas,
                         "vars_por_area": vars_por_area,
                         "results": results},
                        ckpt_file,
                    )
                    pbar.update(1)

            # Área completamente processada?
            if (not STATE["stop_requested"] and
                    len(vars_por_area.get(nome_area, set())) == len(selected_variables)):
                areas_processadas.add(nome_area)
                salvar_checkpoint(
                    {"areas_processadas": areas_processadas,
                     "vars_por_area": vars_por_area,
                     "results": results},
                    ckpt_file,
                )

    finally:
        pbar.close()
        session.close()

    return results

# ---------------------------------------------------------------------------
# Índice global de ficheiros
# ---------------------------------------------------------------------------

def gerar_indice(results: list, output_dir: str, country_iso: str):
    if not results:
        return
    rows = [{
        "Nível":           r.get("nivel", ""),
        "Área":            r.get("area", ""),
        "Variável":        r.get("variable", ""),
        "Registos":        r.get("registros", ""),
        "CSV":             r.get("csv", ""),
        "PNG":             r.get("png", ""),
        "HTML Interativo": r.get("html", ""),
        "PDF":             r.get("pdf", ""),
    } for r in results]
    df = pd.DataFrame(rows)
    idx_path = os.path.join(output_dir, country_iso, "indice_ficheiros.csv")
    df.to_csv(idx_path, index=False, encoding="utf-8-sig")
    logger.info(f"📋 Índice global guardado: {idx_path}")

# ---------------------------------------------------------------------------
# Argparse e ponto de entrada
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="Dados diários da NASA POWER por país (ADM0, ADM1, ADM2).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--country", required=True,
                        help="Código ISO-3 do país (ex: PRT, BRA, USA)")
    parser.add_argument("--start", type=int, required=True,
                        help="Ano inicial (>= 1981)")
    parser.add_argument("--end",   type=int, required=True,
                        help="Ano final (<= ano atual)")
    parser.add_argument("--niveis", nargs="+",
                        default=DEFAULT_NIVEIS,
                        choices=["ADM0", "ADM1", "ADM2", "ADM3"],
                        metavar="NIVEL",
                        help="Níveis a processar (padrão: ADM0 ADM1 ADM2)")
    parser.add_argument("--vars", nargs="+", default=None,
                        metavar="VAR",
                        help="Variáveis específicas (padrão: todas as 12)")
    parser.add_argument("--output", default="nasa_power_data",
                        help="Diretório de saída (padrão: nasa_power_data)")
    parser.add_argument("--relatorios-dir", default=None,
                        help="Pasta com ficheiros .md de relatório contextual")
    parser.add_argument("--checkpoint", default="nasa_power_checkpoint.pkl",
                        help="Base do nome do ficheiro de checkpoint "
                             "(padrão: nasa_power_checkpoint.pkl). "
                             "Será criado um ficheiro por nível, ex: "
                             "nasa_power_checkpoint_ADM1.pkl")
    parser.add_argument("--resume", action="store_true",
                        help="Retomar processamento a partir dos checkpoints existentes")
    parser.add_argument("--clear-checkpoint", action="store_true",
                        help="Apagar todos os checkpoints e recomeçar do zero")
    parser.add_argument("--max-api-retries", type=int, default=3,
                        help="Nº máximo de tentativas por chamada à API (padrão: 3)")
    return parser.parse_args()


def main():
    args = parse_args()

    # Validações
    if args.start < 1981:
        logger.error("❌ O ano inicial deve ser >= 1981.")
        sys.exit(1)
    if args.end > datetime.now().year:
        logger.error(f"❌ O ano final deve ser <= {datetime.now().year}.")
        sys.exit(1)
    if args.start > args.end:
        logger.error("❌ O ano inicial deve ser <= ao ano final.")
        sys.exit(1)

    country_iso = args.country.upper()
    if not any(c.alpha_3 == country_iso for c in pycountry.countries):
        logger.error(f"❌ Código ISO-3 inválido: {country_iso}")
        sys.exit(1)

    selected_vars = args.vars if args.vars else ALL_VARIABLES
    
    # Tolerância a variáveis inexistentes
    valid_vars = []
    for v in selected_vars:
        if v not in ALL_VARIABLES:
            logger.warning(
                f"⚠️ Variável desconhecida ignorada: {v}. "
                "A continuar com as restantes."
            )
        else:
            valid_vars.append(v)
            
    if not valid_vars:
        logger.error("❌ Nenhuma variável válida a processar.")
        sys.exit(1)
        
    selected_vars = valid_vars

    # Pre-flight validation na API da NASA POWER para detetar e remover variáveis inválidas
    logger.info("🔎 A validar variáveis na API da NASA POWER antes de começar...")
    url_test = (
        f"https://power.larc.nasa.gov/api/temporal/daily/point?"
        f"parameters={','.join(selected_vars)}&community=AG"
        f"&longitude=0&latitude=0"
        f"&start={args.start}0101&end={args.start}0101&format=JSON"
    )
    try:
        r_test = requests.get(url_test, timeout=30)
        if r_test.status_code != 200:
            try:
                err_data = r_test.json()
                msgs = err_data.get("messages", [])
                for msg in msgs:
                    if "incorrect" in msg:
                        parts = msg.split("incorrect:")
                        if len(parts) > 1:
                            bad_vars_str = parts[1].replace(".", "").strip()
                            bad_vars = [x.strip() for x in bad_vars_str.split(",")]
                            valid_vars = [v for v in selected_vars if v not in bad_vars]
                            if len(valid_vars) < len(selected_vars):
                                logger.warning(f"⚠️ As seguintes variáveis não são suportadas pela API ou mudaram de nome e serão ignoradas: {', '.join(bad_vars)}")
                                selected_vars = valid_vars
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"⚠️ Não foi possível validar as variáveis antes de arrancar: {e}")

    if not selected_vars:
        logger.error("❌ Nenhuma variável válida a processar após validação na API.")
        sys.exit(1)

    niveis = args.niveis

    # Gerir checkpoints
    ckpt_files = {nivel: _ckpt_path(args.checkpoint, nivel) for nivel in niveis}

    if args.clear_checkpoint:
        for f in ckpt_files.values():
            limpar_checkpoint(f)
        logger.info("🗑️  Todos os checkpoints apagados. A iniciar do zero.")
    elif not args.resume:
        existentes = [f for f in ckpt_files.values() if os.path.exists(f)]
        if existentes:
            logger.warning(
                f"⚠️  Existem checkpoints: {', '.join(existentes)}. "
                "Use --resume para retomar ou --clear-checkpoint para recomeçar."
            )
            sys.exit(1)

    os.makedirs(args.output, exist_ok=True)

    logger.info("=" * 65)
    logger.info("🛰️  NASA POWER Download")
    logger.info(f"   País       : {country_iso}")
    logger.info(f"   Níveis     : {', '.join(niveis)}")
    logger.info(f"   Período    : {args.start} – {args.end}")
    logger.info(f"   Variáveis  : {len(selected_vars)} "
                f"({', '.join(selected_vars[:4])}"
                f"{'...' if len(selected_vars) > 4 else ''})")
    logger.info(f"   Saída      : {args.output}")
    logger.info("=" * 65)

    all_results = []
    niveis_incompletos = []
    STATE["stop_requested"] = False

    for nivel in niveis:
        if STATE["stop_requested"]:
            logger.warning(f"🛑 Paragem solicitada. A saltar {nivel}.")
            break

        logger.info(f"\n{'─'*65}")
        logger.info(f"📂 Nível: {nivel}")
        logger.info(f"{'─'*65}")

        # Descarregar shapefile
        logger.info(f"  📥 A descarregar shapefile {nivel} para {country_iso}...")
        gdf, msg = baixar_shapefile(country_iso, nivel, args.output)
        logger.info(f"     ↳ {msg}")

        ckpt_file = ckpt_files[nivel]

        results = processar_nivel(
            gdf=gdf,
            nivel_adm=nivel,
            selected_variables=selected_vars,
            start_year=args.start,
            end_year=args.end,
            output_dir=args.output,
            country_iso=country_iso,
            relatorios_dir=args.relatorios_dir,
            ckpt_file=ckpt_file,
            max_api_retries=args.max_api_retries,
        )

        all_results.extend(results)

        ckpt = carregar_checkpoint(ckpt_file) or {}
        por_fazer = [
            n for n in nomes_das_areas(gdf)
            if len(ckpt.get("vars_por_area", {}).get(n, ())) < len(selected_vars)
        ]

        if not STATE["stop_requested"] and por_fazer:
            niveis_incompletos.append(nivel)
            logger.warning(
                f"  ⚠️  {nivel}: {len(por_fazer)} áreas por fazer. "
                f"Checkpoint guardado: {ckpt_file}"
            )
        elif not STATE["stop_requested"]:
            logger.info(f"  ✅ {nivel} concluído — {len(results)} ficheiros gerados.")
            limpar_checkpoint(ckpt_file)
        else:
            logger.warning(
                f"  ⚠️  {nivel} interrompido. "
                f"Checkpoint guardado: {ckpt_file}"
            )

    # Índice global
    gerar_indice(all_results, args.output, country_iso)

    if STATE["stop_requested"]:
        logger.warning(
            "\n⚠️  Processamento interrompido. "
            "Execute novamente com --resume para continuar."
        )
    elif niveis_incompletos:
        logger.warning(
            f"\n⚠️  INCOMPLETO em {', '.join(niveis_incompletos)}. "
            "Execute novamente com --resume para continuar."
        )
    else:
        logger.info(
            f"\n✅ Processamento completo — "
            f"{len(all_results)} combinações geradas no total."
        )


if __name__ == "__main__":
    main()
