# NASA POWER Download

Script em Python que descarrega dados climáticos diários da [NASA POWER](https://power.larc.nasa.gov/) (Prediction Of Worldwide Energy Resources) para qualquer país. Para cada área e cada variável cria um CSV, um gráfico, um gráfico interativo e um relatório em PDF.

![Capa](linkedin/capa_link_1200x627.png)

## O que faz

1. Obtém os limites administrativos do país no [geoBoundaries](https://www.geoboundaries.org).
2. Calcula o ponto central de cada área.
3. Pede à NASA os valores diários desse ponto, ano a ano.
4. Grava os ficheiros e um índice com tudo o que foi criado.

Trabalha em três níveis administrativos:

| Nível | O que é | Em Portugal |
|---|---|---|
| `ADM0` | País | 1 ponto |
| `ADM1` | Primeira divisão do país | 20 distritos e regiões autónomas |
| `ADM2` | Segunda divisão do país | 308 municípios |

## Instalação

Precisa de Python 3.10 ou mais recente.

```bash
git clone https://github.com/RCCMenezes/nasa-power.git
cd nasa-power
pip install -r requirements.txt
```

## Como usar

Teste rápido, com um ano e duas variáveis para o país:

```bash
python nasa_power_download.py --country PRT --start 2024 --end 2024 --niveis ADM0 --vars T2M PRECTOT
```

Todos os níveis e todas as variáveis:

```bash
python nasa_power_download.py --country PRT --start 2000 --end 2025
```

No Windows, se aparecerem erros de caracteres no PowerShell, corra antes `$env:PYTHONUTF8 = "1"`.

| Opção | Para que serve | Se não for indicada |
|---|---|---|
| `--country` | Código do país com 3 letras (ISO 3166-1), por exemplo `PRT` ou `BRA` | Obrigatória |
| `--start`, `--end` | Primeiro e último ano, a partir de 1981 | Obrigatórias |
| `--niveis` | Níveis administrativos | `ADM0 ADM1 ADM2` |
| `--vars` | Variáveis a descarregar | As 12 |
| `--output` | Pasta de saída | `nasa_power_data` |
| `--resume` | Continua uma corrida interrompida | |
| `--clear-checkpoint` | Esquece a corrida interrompida e recomeça | |
| `--checkpoint` | Ficheiro onde fica guardado o progresso. Use um por país | `nasa_power_checkpoint.pkl` |
| `--max-api-retries` | Tentativas por pedido à NASA | `3` |
| `--relatorios-dir` | Pasta com textos `relatorio_<VARIÁVEL>.md` a juntar aos PDF | |

Um país inteiro pode demorar horas. Se a corrida parar, ou terminar com a mensagem «INCOMPLETO», repita o mesmo comando com `--resume`. Uma área com anos em falta não é gravada: fica por fazer até à corrida seguinte.

## As variáveis

Todos os valores são diários. «2 m» e «10 m» são a altura acima do solo.

| Código | O que mede | Unidade | Como ler |
|---|---|---|---|
| `T2M` | Temperatura média do ar a 2 m | °C | Média de todo o dia |
| `T2M_MAX` | Temperatura máxima a 2 m | °C | O valor mais alto do dia. Útil para estudar calor extremo |
| `T2M_MIN` | Temperatura mínima a 2 m | °C | O valor mais baixo do dia. Útil para estudar geada e noites quentes |
| `PRECTOT` | Precipitação total | mm/dia | 1 mm é 1 litro de água por metro quadrado. Inclui chuva e neve derretida |
| `RH2M` | Humidade relativa a 2 m | % | Quanto vapor de água o ar tem, face ao máximo que pode conter a essa temperatura |
| `WS2M` | Velocidade do vento a 2 m | m/s | Média do dia. Multiplique por 3,6 para obter km/h. Usada em agricultura |
| `WS10M` | Velocidade do vento a 10 m | m/s | Média do dia, à altura habitual das estações meteorológicas |
| `WD2M` | Direção do vento a 2 m | graus | De onde o vento sopra: 0 ou 360 é norte, 90 é este, 180 é sul, 270 é oeste |
| `WD10M` | Direção do vento a 10 m | graus | Igual a `WD2M`, a 10 m |
| `U2M` | Componente oeste-este do vento a 2 m | m/s | Positivo: o ar desloca-se para este. Negativo: para oeste |
| `V2M` | Componente sul-norte do vento a 2 m | m/s | Positivo: o ar desloca-se para norte. Negativo: para sul |
| `ALLSKY_SFC_SW_DWN` | Radiação solar que chega ao solo, com as nuvens reais | MJ/m²/dia | Energia do sol por metro quadrado. Divida por 3,6 para obter kWh/m²/dia |

Dois cuidados:

- **Direção do vento:** não use a média simples dos graus. A média de 350 e 10 dá 180 (sul), quando o vento vem de norte. O relatório em PDF mostra essa média, mas ela não tem significado. Para uma direção média, use `U2M` e `V2M`.
- **Precipitação:** a NASA chama hoje `PRECTOTCORR` a esta variável. O script aceita o nome antigo e grava-a como `PRECTOT`.

## O que é criado

```text
nasa_power_data/
└── PRT/
    ├── indice_ficheiros.csv
    ├── ADM0/Portugal/
    ├── ADM1/<região>/
    └── ADM2/<município>/
        ├── T2M_2000_2025.csv
        ├── T2M_2000_2025.png
        ├── T2M_2000_2025_interativo.html
        └── T2M_2000_2025_relatorio.pdf
```

O CSV tem uma linha por dia, com ponto decimal e datas aaaa-mm-dd:

```csv
date,value,variable,area,latitude,longitude,year,country
2000-01-01,12.67,T2M_MAX,Portugal,39.59338898233539,-8.516937912521552,2000,PRT
2000-01-02,13.65,T2M_MAX,Portugal,39.59338898233539,-8.516937912521552,2000,PRT
2000-01-03,13.47,T2M_MAX,Portugal,39.59338898233539,-8.516937912521552,2000,PRT
```

Os dias que a NASA ainda não publicou ficam com `value` vazio. Na resposta da NASA vêm com o código -999, que o script retira para não entrar em médias nem gráficos.

Os gráficos e os PDF usam números no formato 28.462,93 e datas dd/mm/aaaa. Esse formato está todo em `formatacao.py`.

## Três exemplos

Resultados reais de uma corrida de 27/12/2026, de 01/01/2000 a 27/12/2026. Os gráficos são os que o script cria.

### 1. Temperatura máxima em Portugal

Mínimo 4,56 °C em 29/01/2006 e máximo 40,98 °C em 03/08/2018.
Ficheiros em [`exemplos/1_portugal_temperatura_maxima`](exemplos/1_portugal_temperatura_maxima).

![Temperatura máxima diária em Portugal](exemplos/1_portugal_temperatura_maxima/T2M_MAX_2000_2026.png)

### 2. Precipitação no distrito de Braga

Máximo diário de 77,45 mm em 15/11/2009.
Ficheiros em [`exemplos/2_braga_precipitacao`](exemplos/2_braga_precipitacao).

![Precipitação diária em Braga](exemplos/2_braga_precipitacao/PRECTOT_2000_2026.png)

### 3. Radiação solar no distrito de Beja

Mínimo 1,17 MJ/m²/dia em 11/11/2026 e máximo 32,16 MJ/m²/dia em 27/06/2022.
Ficheiros em [`exemplos/3_beja_radiacao_solar`](exemplos/3_beja_radiacao_solar).

![Radiação solar diária em Beja](exemplos/3_beja_radiacao_solar/ALLSKY_SFC_SW_DWN_2000_2026.png)

O gráfico interativo (`.html`) abre no navegador depois de descarregado e precisa de internet.

## Limitações

- Os valores são estimativas de satélite e de modelos, não medições de estação.
- Cada área é representada por um só ponto, o seu centro. Não é a média da área.
- A NASA trabalha numa grelha: ½° de latitude por ⅝° de longitude na meteorologia e 1° por 1° na radiação solar. Áreas vizinhas podem ter valores iguais, e diferenças entre bairros de uma cidade não são visíveis.
- Os últimos dias podem vir vazios e ser preenchidos mais tarde.

## Fontes e créditos

- **Dados climáticos:** projeto POWER do Langley Research Center da NASA, financiado pela NASA Earth Science Division. Ao publicar resultados, siga as [regras de referência da NASA POWER](https://power.larc.nasa.gov/docs/referencing/).
- **Limites administrativos:** [geoBoundaries](https://www.geoboundaries.org). Runfola D, Anderson A, Baier H, Crittenden M, Dowker E, Fuhrig S, et al. (2020) geoBoundaries: A global database of political administrative boundaries. PLoS ONE 15(4): e0231866. https://doi.org/10.1371/journal.pone.0231866

## Licença

O código está sob a licença [MIT](LICENSE). Os dados da NASA POWER e os limites do geoBoundaries seguem as condições das respetivas fontes.

Projeto independente, sem ligação à NASA.
