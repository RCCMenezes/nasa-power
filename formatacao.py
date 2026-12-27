"""Formatação única do projeto: números 28.462,93 (sem arredondar) e datas dd/mm/aaaa.

Também converte o código -999 da NASA POWER ("sem dados") em valor vazio.
"""
import math
from decimal import Decimal

import pandas as pd

SEM_DADOS = -999.0


def limpar_sem_dados(valores: pd.Series) -> pd.Series:
    """Troca o código -999 por vazio, para não entrar em cálculos nem gráficos."""
    numeros = pd.to_numeric(valores, errors="coerce")
    return numeros.mask(numeros == SEM_DADOS)


def soma_exata(valores: pd.Series) -> Decimal:
    """Soma decimal, sem o ruído da soma em vírgula flutuante."""
    return sum((Decimal(str(v)) for v in valores.dropna()), Decimal(0))


def fmt_num(valor) -> str:
    """Número no formato 28.462,93, com todas as casas que o cálculo garante."""
    if not isinstance(valor, Decimal):
        valor = float(valor)
        if not math.isfinite(valor):
            return "sem dados"
        # 15 algarismos significativos: o limite exato de um float
        valor = Decimal(format(valor, ".15g"))
    texto = format(valor, ",f")
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto.replace(",", "_").replace(".", ",").replace("_", ".")


def fmt_data(data) -> str:
    return pd.Timestamp(data).strftime("%d/%m/%Y")


def formatar_eixos(ax, datas: bool = True) -> None:
    """Eixos de um gráfico matplotlib no padrão do projeto."""
    from matplotlib.dates import AutoDateLocator, DateFormatter
    from matplotlib.ticker import FuncFormatter

    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_num(v)))
    if datas:
        ax.xaxis.set_major_locator(AutoDateLocator(maxticks=8))
        ax.xaxis.set_major_formatter(DateFormatter("%d/%m/%Y"))
