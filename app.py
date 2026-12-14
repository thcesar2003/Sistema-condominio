import streamlit as st
import pandas as pd
import plotly.express as px
import io
import re
import unicodedata
from datetime import datetime
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER

# ============================================================
# SAN REMO - GESTÃO FINANCEIRA | VERSÃO 5
# Auditoria de classificações + dashboard executivo + comparação mensal + fundo separado
#
# Regra financeira:
#   saldo final real do mês = saldo inicial do mês seguinte
#
# O extrato possui linhas de saldo que aparecem, em alguns dias,
# antes dos lançamentos daquele mesmo dia. Por isso o sistema:
#   1) separa lançamentos de linhas de saldo;
#   2) soma somente os lançamentos no movimento;
#   3) identifica o saldo diário pela DATA, não pela posição da linha;
#   4) prioriza "SALDO EM CONTA CORRENTE";
#   5) usa "SALDO TOTAL DISPONÍVEL DIA" quando não houver saldo
#      explícito de conta corrente naquele dia;
#   6) usa o último saldo real do mês como fechamento;
#   7) carrega esse fechamento para a abertura do mês seguinte.
#
# Conferência confirmada no extrato enviado:
# 30/04/2026: saldo = R$ 40.451,52
# 05/05/2026:
#   - R$ 1.456,21
#   - R$    15,02
#   + R$13.000,00
#   = R$11.528,77 de movimento
# 40.451,52 + 11.528,77 = R$51.980,29
#
# ============================================================

st.set_page_config(
    page_title="San Remo • Gestão Condominial",
    page_icon="🏢",
    layout="wide",
    initial_sidebar_state="expanded",
)

URL_DRIVE = "https://drive.google.com/uc?export=download&id=1DY8-BcxRhWZYPW2rhf07sZBraZk5akTe"
NOME_FUNDO = "Fundo de reserva do condominio"
SALDO_INICIAL_FUNDO = 45881.72

def normalizar_texto(valor):
    if pd.isna(valor):
        return ""
    texto = str(valor).strip().lower()
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")

def dinheiro(valor):
    try:
        return f"R$ {float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "R$ 0,00"

def limpar_valor(serie):
    if pd.api.types.is_numeric_dtype(serie):
        return pd.to_numeric(serie, errors="coerce")
    s = serie.astype(str).str.strip()
    s = s.str.replace("R$", "", regex=False).str.replace(" ", "", regex=False)
    s = s.str.replace("(", "-", regex=False).str.replace(")", "", regex=False)
    s = s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    return pd.to_numeric(s, errors="coerce")

def encontrar_coluna(df, nomes):
    mapa = {normalizar_texto(c): c for c in df.columns}
    for nome in nomes:
        chave = normalizar_texto(nome)
        if chave in mapa:
            return mapa[chave]
    for c in df.columns:
        nc = normalizar_texto(c)
        if any(normalizar_texto(n) in nc for n in nomes):
            return c
    return None

# ============================================================
# CLASSIFICAÇÃO
# ============================================================

REGRAS = {
    "Consumo - Água": ["sabesp", "saae", "agua", "saneamento", "esgoto"],
    "Consumo - Energia": ["enel", "edp", "elektro", "energia eletrica", "energia"],
    "Consumo - Gás": ["comgas", "gas natural", "gas encanado"],
    "Consumo - Telefone/Internet": ["vivo", "claro", "tim", "oi ", "telefonia", "internet", "fibra", "telefon"],
    "Salários": ["salario", "folha", "pagamento funcionario", "pagamento de funcionario", "pro labore"],
    "Funcionários - Encargos": ["fgts", "inss", "gps", "e-social", "esocial", "irrf", "contribuicao previdenciaria"],
    "Funcionários - Benefícios": ["vale transporte", "vt ", "vale refeicao", "vale alimentacao", "alelo", "ticket", "cesta basica", "beneficio"],
    "Funcionários - Férias/13º": ["ferias", "decimo terceiro", "13 salario", "13º", "abono"],
    "Funcionários - Rescisões": ["rescisao", "multa fgts", "aviso previo"],
    "Terceirização - Portaria/Segurança": ["portaria", "seguranca", "vigilancia", "vigia", "controlador de acesso"],
    "Terceirização - Limpeza": ["limpeza terceirizada", "conservacao", "asseio", "limpeza"],
    "Administradora": ["administradora", "assessoria condominial", "gestao condominial"],
    "Garantidora": ["garantidora", "garantia de recebiveis"],
    "Elevadores": ["elevador", "elevadores", "qualita", "manutencao elevador"],
    "Manutenção": ["manutencao", "conserto", "reparo", "assistencia tecnica"],
    "Limpeza/Material": ["material de limpeza", "produto de limpeza", "detergente", "desinfetante", "saco de lixo"],
    "Jardinagem": ["jardinagem", "jardim", "paisagismo", "poda"],
    "Piscina": ["piscina", "cloro", "tratamento piscina"],
    "Segurança Eletrônica": ["intelbras", "cftv", "camera", "alarme", "monitoramento"],
    "Equipamentos": ["bomba", "motor", "gerador", "equipamento"],
    "Obras/Reformas": ["obra", "reforma", "pintura", "impermeabilizacao", "construcao"],
    "Seguros": ["seguro", "apolice"],
    "Impostos/Taxas": ["tributo", "imposto", "taxa", "iss", "darf", "prefeitura"],
    "Jurídico": ["advogado", "advocacia", "juridico", "processo"],
    "Contabilidade": ["contabilidade", "contador", "contabil"],
}

def contem_termo(texto, termo):
    """Busca por palavra/frase inteira para evitar falsos positivos (ex.: gás/pragas)."""
    termo = normalizar_texto(termo).strip()
    if not termo:
        return False
    padrao = r"(?<![a-z0-9])" + re.escape(termo).replace(r"\ ", r"\s+") + r"(?![a-z0-9])"
    return re.search(padrao, texto) is not None


def classificar_linha(row, col_valor, col_lanc, col_cnpj, col_razao):
    txt_lanc = normalizar_texto(row.get(col_lanc, "")) if col_lanc else ""
    txt_cnpj = str(row.get(col_cnpj, "")).strip() if col_cnpj and pd.notna(row.get(col_cnpj)) else ""
    txt_razao = normalizar_texto(row.get(col_razao, "")) if col_razao else ""
    valor = float(row.get(col_valor, 0) or 0)
    tipo = "Entrada" if valor > 0 else ("Saída" if valor < 0 else "Neutro")
    texto = normalizar_texto(f"{txt_lanc} {txt_razao} {txt_cnpj}")
    texto_compacto = re.sub(r"[^a-z0-9]", "", texto)

    # Fundo: transferência da conta corrente para aplicação.
    if "aplicacao privilege int" in txt_lanc or "privilege int" in txt_lanc:
        return NOME_FUNDO

    # Receitas de antenas.
    if "universal telecom" in texto or "directnet" in texto or "direct net" in texto:
        return "Locações de espaço - Antenas"

    # Entrada de salão.
    if tipo == "Entrada" and abs(valor - 150.0) < 0.01:
        return "Salão de festas"

    # Mercadinho.
    if "51877768000189" in re.sub(r"\D", "", txt_cnpj) or "51877768000189" in re.sub(r"\D", "", texto):
        return "Mercadinho"

    # Não classificar créditos como despesas.
    if tipo == "Entrada":
        return "Receitas"

    # Correções confirmadas na auditoria das 594 saídas.
    if "ddxx" in texto_compacto or "dxx" in texto_compacto:
        return "Controle de pragas"
    if "sispag salarios" in texto or "sispag salario" in texto:
        return "Salários"
    if ("tar cobranca exp" in texto or "tar/custas cobranca" in texto
            or "tar custas cobranca" in texto or "tarifa cobranca" in texto):
        return "Bancárias"

    # Tarifas bancárias devem ser reconhecidas antes das regras genéricas.
    if any(t in texto for t in ("tarifa bancaria", "tarifa banc", "tar cobranca", "tar/custas cobranca")):
        return "Bancárias"

    # Regras de saída com correspondência por palavra/frase, sem capturar pedaços de outras palavras.
    for categoria, palavras in REGRAS.items():
        if any(contem_termo(texto, palavra) for palavra in palavras):
            return categoria

    return "Outras Despesas"

# ============================================================
# LEITURA DO EXTRATO
# ============================================================

@st.cache_data(ttl=300)
def carregar_dados():
    # Lê primeiro sem cabeçalho para não perder as linhas de saldo.
    raw = pd.read_excel(URL_DRIVE, header=None)

    linha_cabecalho = 0
    for idx, row in raw.iterrows():
        linha = " ".join(normalizar_texto(v) for v in row.values if pd.notna(v))
        if "valor" in linha and ("data" in linha or "lancamento" in linha):
            linha_cabecalho = idx
            break

    df = pd.read_excel(URL_DRIVE, header=linha_cabecalho)
    df.columns = [str(c).strip() for c in df.columns]
    return df

try:
    df = carregar_dados()
except Exception as e:
    st.error(f"Não foi possível ler o arquivo do Google Drive: {e}")
    st.stop()

col_valor = encontrar_coluna(df, ["valor", "valor r$", "valor (r$)", "amount"])
col_data = encontrar_coluna(df, ["data", "data lançamento", "data lancamento", "date"])
col_lanc = encontrar_coluna(df, ["lançamento", "lancamento", "histórico", "historico"])
col_cnpj = encontrar_coluna(df, ["cpf/cnpj", "cpf", "cnpj", "documento"])
col_razao = encontrar_coluna(df, ["razão social", "razao social", "fornecedor", "favorecido"])

if not col_valor or not col_data:
    st.error("Não encontrei as colunas obrigatórias de Data e Valor.")
    st.write("Colunas encontradas:", list(df.columns))
    st.stop()

# ------------------------------------------------------------
# Identificação segura da coluna de saldo.
# Preferimos saldo da conta corrente. Se não houver, usamos
# saldo total disponível como referência bancária do extrato.
# ------------------------------------------------------------

col_saldo_cc = encontrar_coluna(df, [
    "saldo em conta corrente",
    "saldo conta corrente",
    "saldo da conta corrente",
    "saldo corrente",
    "saldo cc",
    "saldo c/c",
])

col_saldo_total = encontrar_coluna(df, [
    "saldo total disponível dia",
    "saldo total disponivel dia",
])

col_saldo_generico = encontrar_coluna(df, [
    "saldo",
    "balance",
])

df["_Valor"] = limpar_valor(df[col_valor])
df["_Data"] = pd.to_datetime(df[col_data], dayfirst=True, errors="coerce")

# Linha de saldo NÃO é lançamento.
texto_lanc = df[col_lanc].fillna("").astype(str).map(normalizar_texto) if col_lanc else pd.Series("", index=df.index)

df["_EhSaldoCC"] = texto_lanc.str.contains("saldo em conta corrente", regex=False)
df["_EhSaldoTotal"] = texto_lanc.str.contains("saldo total disponivel dia", regex=False)
df["_EhSaldoAnterior"] = texto_lanc.str.contains("saldo anterior", regex=False)

# Detecta saldo na coluna quando houver valor nela.
df["_SaldoCC"] = pd.NA
df["_SaldoTotal"] = pd.NA

if col_saldo_cc:
    df["_SaldoCC"] = limpar_valor(df[col_saldo_cc])
if col_saldo_total:
    df["_SaldoTotal"] = limpar_valor(df[col_saldo_total])

# Alguns extratos colocam "SALDO..." na coluna Lançamento e o número
# na coluna Saldo. Se só existir coluna genérica, aproveitamos.
if col_saldo_generico:
    gen = limpar_valor(df[col_saldo_generico])
    if not col_saldo_cc:
        df.loc[df["_EhSaldoCC"], "_SaldoCC"] = gen[df["_EhSaldoCC"]]
    if not col_saldo_total:
        df.loc[df["_EhSaldoTotal"], "_SaldoTotal"] = gen[df["_EhSaldoTotal"]]

# Linhas de saldo reconhecidas são retiradas dos lançamentos.
df["_EhLinhaSaldo"] = (
    df["_EhSaldoCC"] |
    df["_EhSaldoTotal"] |
    df["_EhSaldoAnterior"] |
    texto_lanc.str.contains("saldo", regex=False)
)

lanc = df[(df["_Valor"].notna()) & (~df["_EhLinhaSaldo"]) & (df["_Data"].notna())].copy()
lanc["_Ordem"] = lanc.index

lanc["Tipo"] = lanc["_Valor"].apply(lambda x: "Entrada" if x > 0 else ("Saída" if x < 0 else "Neutro"))
lanc["Valor_Absoluto"] = lanc["_Valor"].abs()
lanc["Categoria"] = lanc.apply(
    lambda row: classificar_linha(row, "_Valor", col_lanc, col_cnpj, col_razao),
    axis=1,
)
lanc["Mes"] = lanc["_Data"].dt.to_period("M").astype(str)

# ============================================================
# SALDOS DIÁRIOS REAIS
# ============================================================

saldo_rows = df[df["_Data"].notna()].copy()

# Para cada dia:
# 1. se houver saldo em conta corrente, ele vence;
# 2. senão, saldo total disponível;
# 3. se houver vários registros do mesmo tipo, usamos o último valor
#    existente na própria planilha.
def construir_saldos_diarios(base):
    rows = []
    for data, g in base.groupby("_Data"):
        g = g.sort_index()

        cc = g[g["_SaldoCC"].notna()]
        total = g[g["_SaldoTotal"].notna()]

        saldo = None
        origem = None

        if not cc.empty:
            saldo = float(cc.iloc[-1]["_SaldoCC"])
            origem = "Saldo em conta corrente"
        elif not total.empty:
            saldo = float(total.iloc[-1]["_SaldoTotal"])
            origem = "Saldo total disponível do dia"
        else:
            continue

        rows.append({
            "Data": pd.Timestamp(data),
            "Saldo Real": saldo,
            "Origem": origem,
        })

    out = pd.DataFrame(rows)
    if not out.empty:
        out = out.sort_values("Data").reset_index(drop=True)
    return out

saldos_diarios = construir_saldos_diarios(saldo_rows)

# Saldo anterior ao primeiro lançamento de 2026, quando existente.
saldo_anterior = None
if not saldos_diarios.empty:
    ant = saldo_rows[
        (saldo_rows["_Data"] < pd.Timestamp("2026-01-01")) &
        (saldo_rows["_SaldoCC"].notna() | saldo_rows["_SaldoTotal"].notna())
    ]
    if not ant.empty:
        cc = ant[ant["_SaldoCC"].notna()]
        if not cc.empty:
            saldo_anterior = float(cc.sort_index().iloc[-1]["_SaldoCC"])
        else:
            total = ant[ant["_SaldoTotal"].notna()]
            if not total.empty:
                saldo_anterior = float(total.sort_index().iloc[-1]["_SaldoTotal"])

if saldo_anterior is None:
    # Fallback somente se o extrato não trouxer saldo anterior.
    saldo_anterior = 0.0

# ============================================================
# CRONOGRAMA MENSAL
# ============================================================

def resumo_periodo(g):
    entradas = g[(g["Tipo"] == "Entrada") & (g["Categoria"] != NOME_FUNDO)]["Valor_Absoluto"].sum()
    despesas = g[(g["Tipo"] == "Saída") & (g["Categoria"] != NOME_FUNDO)]["Valor_Absoluto"].sum()

    fundo_saida = g[(g["Categoria"] == NOME_FUNDO) & (g["Tipo"] == "Saída")]["Valor_Absoluto"].sum()
    fundo_entrada = g[(g["Categoria"] == NOME_FUNDO) & (g["Tipo"] == "Entrada")]["Valor_Absoluto"].sum()

    return {
        "entradas": float(entradas),
        "despesas": float(despesas),
        "resultado": float(entradas - despesas),
        "fundo_saida": float(fundo_saida),
        "fundo_entrada": float(fundo_entrada),
        "fundo_liquido": float(fundo_saida - fundo_entrada),
    }

def cronograma_mensal(d, saldo_abertura, fundo_abertura):
    if d.empty:
        return pd.DataFrame()

    meses = sorted(d["Mes"].dropna().unique())
    saldo = float(saldo_abertura)
    fundo = float(fundo_abertura)
    linhas = []

    for mes in meses:
        g = d[d["Mes"] == mes].sort_values(["_Data", "_Ordem"])
        r = resumo_periodo(g)

        movimento = r["resultado"] - r["fundo_liquido"]
        saldo_calculado = saldo + movimento

        # Fechamento REAL:
        # escolhemos o último dia do mês que tenha saldo bancário.
        # A posição da linha não importa.
        p = pd.Period(mes, freq="M")
        sd = saldos_diarios[
            (saldos_diarios["Data"] >= p.start_time) &
            (saldos_diarios["Data"] <= p.end_time)
        ]

        if not sd.empty:
            ultimo = sd.iloc[-1]
            saldo_real = float(ultimo["Saldo Real"])
            data_saldo = ultimo["Data"]
            origem = ultimo["Origem"]
            ajuste = saldo_real - saldo_calculado
            saldo_final = saldo_real
        else:
            saldo_real = None
            data_saldo = None
            origem = "Calculado"
            ajuste = None
            saldo_final = saldo_calculado

        fundo += r["fundo_liquido"]

        linhas.append({
            "Mês": mes,
            "Saldo Inicial": saldo,
            "Entradas": r["entradas"],
            "Despesas": r["despesas"],
            "Resultado Operacional": r["resultado"],
            "Fundo no Mês": r["fundo_liquido"],
            "Fundo Acumulado": fundo,
            "Movimento Conta Corrente": movimento,
            "Saldo Calculado": saldo_calculado,
            "Saldo Real do Extrato": saldo_real,
            "Ajuste de Conciliação": ajuste,
            "Saldo Final": saldo_final,
            "Data do Saldo Real": data_saldo,
            "Origem do Saldo": origem,
            "Lançamentos": len(g),
        })

        # REGRA PRINCIPAL:
        # fechamento real deste mês = abertura do próximo mês.
        saldo = float(saldo_final)

    return pd.DataFrame(linhas)

df_mensal = cronograma_mensal(lanc, saldo_anterior, SALDO_INICIAL_FUNDO)

# ============================================================
# NAVEGAÇÃO LATERAL
# ============================================================

st.markdown("""
<style>
[data-testid="stSidebar"] {
    left: auto !important;
    right: 0 !important;
    border-left: 1px solid rgba(128,128,128,.22);
    border-right: 0;
}
[data-testid="stSidebar"] > div:first-child {
    right: 0;
}
[data-testid="stAppViewContainer"] > .main {
    margin-right: 0;
}
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] h2 {
    font-size: 1.05rem;
}
.nav-title {
    font-size: 1.25rem;
    font-weight: 750;
    letter-spacing: .02em;
    margin-bottom: .2rem;
}
.nav-subtitle {
    color: #8b95a5;
    font-size: .78rem;
    margin-bottom: 1rem;
}
</style>
""", unsafe_allow_html=True)

st.sidebar.markdown('<div class="nav-title">🏢 SAN REMO</div><div class="nav-subtitle">Gestão financeira condominial</div>', unsafe_allow_html=True)

if st.sidebar.button("🔄 Atualizar dados", use_container_width=True, type="primary"):
    st.cache_data.clear()
    st.rerun()

st.sidebar.divider()
paginas = [
    "📊 Dashboard",
    "📈 Comparação mês a mês",
    "📅 Relatório Mensal",
    "📄 PDF Mensal",
    "🏦 Fundo de Reserva",
    "💳 Saldo Bancário",
    "👷 Funcionários",
    "💡 Consumo",
    "🛠️ Manutenção",
    "💸 Despesas",
    "🔎 Pesquisa",
    "🧠 Classificação",
    "📋 Dados",
]
pagina = st.sidebar.radio("MENU PRINCIPAL", paginas, index=0, label_visibility="visible")
st.sidebar.caption("Dados atualizados diretamente do extrato bancário.")

# Filtros globais deixam de interferir nas demais telas.
# Cada relatório possui seus próprios filtros locais.
df_filtrado = lanc.copy()

# ============================================================
# CABEÇALHO
# ============================================================

col_logo, col_titulo = st.columns([1, 5])
with col_logo:
    try:
        st.image("logo.jpg", width=110)
    except Exception:
        st.write("")
st.title("Condomínio Jardim San Remo")
st.caption("Gestão financeira • Entradas • Saídas • Consumo • Funcionários • Manutenção • Fundo de Reserva • Saldo bancário")

# Conferência especial do período solicitado.
check = lanc[
    (lanc["_Data"] >= pd.Timestamp("2026-04-30")) &
    (lanc["_Data"] <= pd.Timestamp("2026-05-05"))
].copy()

saldo_3004 = saldos_diarios[saldos_diarios["Data"] == pd.Timestamp("2026-04-30")]
saldo_0505 = saldos_diarios[saldos_diarios["Data"] == pd.Timestamp("2026-05-05")]

if not saldo_3004.empty and not saldo_0505.empty:
    saldo_3004_v = float(saldo_3004.iloc[-1]["Saldo Real"])
    saldo_0505_v = float(saldo_0505.iloc[-1]["Saldo Real"])
else:
    saldo_3004_v = None
    saldo_0505_v = None

# KPIs
res = resumo_periodo(lanc)
ultimo_saldo = df_mensal.iloc[-1]["Saldo Final"] if not df_mensal.empty else 0
ultimo_fundo = df_mensal.iloc[-1]["Fundo Acumulado"] if not df_mensal.empty else SALDO_INICIAL_FUNDO

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("💰 Entradas", dinheiro(res["entradas"]))
c2.metric("💸 Despesas", dinheiro(res["despesas"]))
c3.metric("📈 Resultado operacional", dinheiro(res["resultado"]))
c4.metric("🏦 Fundo acumulado", dinheiro(ultimo_fundo))
c5.metric("💳 Saldo corrente", dinheiro(ultimo_saldo))

# ============================================================
# DASHBOARD
# ============================================================

if pagina == "📊 Dashboard":
    st.subheader("📊 Dashboard executivo — situação financeira do condomínio")

    if not df_mensal.empty:
        atual = df_mensal.iloc[-1]
        primeiro = df_mensal.iloc[0]
        total_ano_entradas = float(df_mensal["Entradas"].sum())
        total_ano_despesas = float(df_mensal["Despesas"].sum())
        resultado_ano = total_ano_entradas - total_ano_despesas
        saldo_variacao = float(atual["Saldo Final"] - primeiro["Saldo Inicial"])
        despesas_atual = float(atual["Despesas"])
        entradas_atual = float(atual["Entradas"])

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Saldo bancário atual", dinheiro(atual["Saldo Final"]),
                  delta=dinheiro(saldo_variacao) + " desde a abertura do ano")
        k2.metric("Fundo de reserva", dinheiro(atual["Fundo Acumulado"]))
        k3.metric("Resultado do último mês", dinheiro(atual["Resultado Operacional"]))
        k4.metric("Resultado acumulado no ano", dinheiro(resultado_ano))

        k5, k6, k7 = st.columns(3)
        k5.metric("Entradas acumuladas", dinheiro(total_ano_entradas))
        k6.metric("Despesas acumuladas", dinheiro(total_ano_despesas))
        k7.metric("Movimentações analisadas", f"{len(lanc):,}".replace(",", "."))

        st.markdown("#### Como está o caixa")
        if despesas_atual > entradas_atual:
            st.warning("No último mês, as despesas superaram as entradas.")
        else:
            st.success("No último mês, as entradas cobriram as despesas operacionais.")

    if not df_mensal.empty:
        comp = df_mensal.melt(
            id_vars=["Mês"],
            value_vars=["Entradas", "Despesas"],
            var_name="Tipo",
            value_name="Valor",
        )
        fig = px.bar(comp, x="Mês", y="Valor", color="Tipo", barmode="group",
                     title="Entradas x Despesas")
        st.plotly_chart(fig, use_container_width=True)

        fig2 = px.line(
            df_mensal,
            x="Mês",
            y=["Saldo Inicial", "Saldo Final"],
            markers=True,
            title="Transposição de saldo mês a mês",
        )
        st.plotly_chart(fig2, use_container_width=True)

        fig3 = px.line(
            df_mensal,
            x="Mês",
            y="Fundo Acumulado",
            markers=True,
            title="Fundo de Reserva acumulado",
        )
        st.plotly_chart(fig3, use_container_width=True)

# ============================================================
# COMPARAÇÃO MÊS A MÊS
# ============================================================

if pagina == "📈 Comparação mês a mês":
    st.subheader("📈 Comparação mês a mês")
    if df_mensal.empty:
        st.info("Não há dados mensais para comparar.")
    else:
        categorias_comparar = sorted(lanc["Categoria"].dropna().unique().tolist())
        selecionadas = st.multiselect(
            "Categorias de despesas para comparar",
            categorias_comparar,
            default=[c for c in ["Salários", "Consumo - Água", "Consumo - Energia", "Consumo - Gás", "Consumo - Telefone/Internet", "Manutenção"] if c in categorias_comparar],
            key="comparacao_categorias_v5",
        )
        mensal_cat = (lanc[lanc["Tipo"] == "Saída"]
                      .pivot_table(index="Mes", columns="Categoria", values="Valor_Absoluto", aggfunc="sum", fill_value=0)
                      .sort_index())
        if selecionadas:
            disponiveis = [c for c in selecionadas if c in mensal_cat.columns]
            if disponiveis:
                st.dataframe(mensal_cat[disponiveis].T.style.format(dinheiro), use_container_width=True)
                comp_cat = mensal_cat[disponiveis].reset_index().melt(id_vars="Mes", var_name="Categoria", value_name="Valor")
                fig_cat = px.bar(comp_cat, x="Mes", y="Valor", color="Categoria", barmode="group", title="Evolução das despesas por categoria")
                st.plotly_chart(fig_cat, use_container_width=True)
            else:
                st.info("As categorias selecionadas não possuem movimentações no período.")
        resumo_comp = df_mensal[["Mês", "Entradas", "Despesas", "Resultado Operacional", "Saldo Final", "Fundo Acumulado"]].copy()
        st.markdown("#### Indicadores financeiros por mês")
        st.dataframe(resumo_comp.style.format({c: dinheiro for c in resumo_comp.columns if c != "Mês"}),
                     use_container_width=True, hide_index=True)
        fig_res = px.bar(resumo_comp, x="Mês", y=["Entradas", "Despesas"], barmode="group", title="Entradas x despesas por mês")
        st.plotly_chart(fig_res, use_container_width=True)

# ============================================================
# RELATÓRIO MENSAL
# ============================================================

if pagina == "📅 Relatório Mensal":
    st.subheader("📅 Relatório mensal — conciliação real")

    st.markdown("#### Filtros do relatório")
    f_mes, f_cat, f_tipo = st.columns([1.2, 2, 1])
    meses_disponiveis = sorted(df_mensal["Mês"].dropna().unique().tolist())
    with f_mes:
        mes_relatorio = st.selectbox(
            "Mês", ["Todos"] + meses_disponiveis,
            index=len(meses_disponiveis), key="rel_mes"
        )
    with f_cat:
        categorias_disponiveis = sorted(lanc["Categoria"].dropna().unique().tolist())
        categorias_relatorio = st.multiselect(
            "Categorias", categorias_disponiveis, key="rel_categorias"
        )
    with f_tipo:
        tipo_relatorio = st.selectbox(
            "Movimentação", ["Todas", "Entrada", "Saída"], key="rel_tipo"
        )

    lanc_relatorio = lanc.copy()
    if mes_relatorio != "Todos":
        lanc_relatorio = lanc_relatorio[lanc_relatorio["Mes"] == mes_relatorio]
    if categorias_relatorio:
        lanc_relatorio = lanc_relatorio[lanc_relatorio["Categoria"].isin(categorias_relatorio)]
    if tipo_relatorio != "Todas":
        lanc_relatorio = lanc_relatorio[lanc_relatorio["Tipo"] == tipo_relatorio]


    cols = [
        "Mês", "Saldo Inicial", "Entradas", "Despesas",
        "Resultado Operacional", "Fundo no Mês", "Fundo Acumulado",
        "Movimento Conta Corrente", "Saldo Calculado",
        "Saldo Real do Extrato", "Ajuste de Conciliação",
        "Saldo Final", "Data do Saldo Real", "Origem do Saldo",
    ]
    view = df_mensal[cols].copy()

    if mes_relatorio != "Todos":
        view = view[view["Mês"] == mes_relatorio]

    st.dataframe(
        view.style.format({
            "Saldo Inicial": dinheiro,
            "Entradas": dinheiro,
            "Despesas": dinheiro,
            "Resultado Operacional": dinheiro,
            "Fundo no Mês": dinheiro,
            "Fundo Acumulado": dinheiro,
            "Movimento Conta Corrente": dinheiro,
            "Saldo Calculado": dinheiro,
            "Saldo Real do Extrato": dinheiro,
            "Ajuste de Conciliação": dinheiro,
            "Saldo Final": dinheiro,
        }),
        use_container_width=True,
        hide_index=True,
    )

    st.markdown("#### Movimentações conforme os filtros")
    if lanc_relatorio.empty:
        st.info("Nenhuma movimentação encontrada com os filtros selecionados.")
    else:
        colunas_detalhe = ["_Data", col_lanc, col_razao, "_Valor", "Tipo", "Categoria"]
        detalhe = lanc_relatorio[colunas_detalhe].sort_values("_Data").copy()
        detalhe = detalhe.rename(columns={
            "_Data": "Data", col_lanc: "Lançamento",
            col_razao: "Razão Social", "_Valor": "Valor"
        })
        st.dataframe(
            detalhe.style.format({"Valor": dinheiro}),
            use_container_width=True, hide_index=True
        )

    st.info(
        "Regra: o SALDO FINAL REAL de um mês vira automaticamente o SALDO INICIAL do mês seguinte. "
        "O sistema não usa mais ajuste fixo para 05/05/2026."
    )

    # Conferência explícita pedida pelo usuário.
    st.markdown("### 🔎 Conferência 30/04/2026 → 05/05/2026")
    if saldo_3004_v is not None and saldo_0505_v is not None:
        mov_0505 = check[check["_Data"] == pd.Timestamp("2026-05-05")]["_Valor"].sum()
        calculo = saldo_3004_v + mov_0505
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Saldo 30/04", dinheiro(saldo_3004_v))
        c2.metric("Movimento 05/05", dinheiro(mov_0505))
        c3.metric("Calculado 05/05", dinheiro(calculo))
        c4.metric("Extrato 05/05", dinheiro(saldo_0505_v))

        st.dataframe(
            check[["_Data", col_lanc, col_razao, "_Valor", "Categoria"]]
            .sort_values("_Data")
            .rename(columns={"_Data": "Data", "_Valor": "Valor"}),
            use_container_width=True,
            hide_index=True,
        )

        if abs(calculo - saldo_0505_v) < 0.01:
            st.success("✅ CONFERÊNCIA PERFEITA: R$ 40.451,52 + R$ 11.528,77 = R$ 51.980,29.")
        else:
            st.error(f"❌ Divergência encontrada: {dinheiro(calculo - saldo_0505_v)}.")
    else:
        st.warning("Não foi possível localizar os dois saldos reais no extrato.")

# ============================================================
# PDF
# ============================================================

def tabela_pdf(rows, headers, widths):
    t = Table([headers] + rows, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#CBD5E1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (-1, 1), (-1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t

def gerar_pdf(df_mes, dados_mes, mes_nome):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=landscape(A4),
        rightMargin=25, leftMargin=25, topMargin=25, bottomMargin=25
    )
    styles = getSampleStyleSheet()
    titulo = ParagraphStyle("Titulo", parent=styles["Heading1"], fontSize=18, alignment=TA_CENTER)
    h2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=12)

    r = resumo_periodo(df_mes)

    story = [
        Paragraph("SAN REMO — RELATÓRIO FINANCEIRO MENSAL", titulo),
        Paragraph(f"Mês: {mes_nome} | Emissão: {datetime.now().strftime('%d/%m/%Y %H:%M')}", styles["Normal"]),
        Spacer(1, 12),
    ]

    resumo = [
        ["SALDO INICIAL", "ENTRADAS", "DESPESAS", "RESULTADO", "FUNDO ACUM.", "SALDO FINAL"],
        [
            dinheiro(dados_mes["Saldo Inicial"]),
            dinheiro(r["entradas"]),
            dinheiro(r["despesas"]),
            dinheiro(r["resultado"]),
            dinheiro(dados_mes["Fundo Acumulado"]),
            dinheiro(dados_mes["Saldo Final"]),
        ],
    ]
    rt = Table(resumo, colWidths=[120] * 6)
    rt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F4F6")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("GRID", (0, 0), (-1, -1), .5, colors.HexColor("#CBD5E1")),
    ]))
    story += [rt, Spacer(1, 15)]

    entradas = df_mes[(df_mes["Tipo"] == "Entrada") & (df_mes["Categoria"] != NOME_FUNDO)]
    story.append(Paragraph("1. ENTRADAS", h2))
    if entradas.empty:
        story.append(Paragraph("Nenhuma entrada.", styles["Normal"]))
    else:
        ag = entradas.groupby("Categoria")["Valor_Absoluto"].sum().sort_values(ascending=False)
        rows = [[str(k), dinheiro(v)] for k, v in ag.items()]
        rows.append(["TOTAL DE ENTRADAS", dinheiro(entradas["Valor_Absoluto"].sum())])
        story.append(tabela_pdf(rows, ["Categoria", "Valor"], [600, 150]))

    story.append(Spacer(1, 10))

    despesas = df_mes[(df_mes["Tipo"] == "Saída") & (df_mes["Categoria"] != NOME_FUNDO)]
    story.append(Paragraph("2. DESPESAS OPERACIONAIS", h2))
    if despesas.empty:
        story.append(Paragraph("Nenhuma despesa.", styles["Normal"]))
    else:
        ag = despesas.groupby("Categoria")["Valor_Absoluto"].sum().sort_values(ascending=False)
        rows = [[str(k), dinheiro(v)] for k, v in ag.items()]
        rows.append(["TOTAL DE DESPESAS", dinheiro(despesas["Valor_Absoluto"].sum())])
        story.append(tabela_pdf(rows, ["Categoria", "Valor"], [600, 150]))

    story.append(Spacer(1, 10))
    story.append(Paragraph("3. FUNDO DE RESERVA", h2))
    fundo = df_mes[df_mes["Categoria"] == NOME_FUNDO]
    fundo_val = float(fundo[fundo["Tipo"] == "Saída"]["Valor_Absoluto"].sum())
    story.append(tabela_pdf(
        [["Transferido para o fundo", dinheiro(fundo_val)],
         ["Fundo acumulado", dinheiro(dados_mes["Fundo Acumulado"])]],
        ["Descrição", "Valor"], [600, 150]
    ))

    story.append(Spacer(1, 10))
    story.append(Paragraph("4. CONCILIAÇÃO BANCÁRIA", h2))
    story.append(tabela_pdf(
        [
            ["Saldo inicial", dinheiro(dados_mes["Saldo Inicial"])],
            ["Movimento da conta corrente", dinheiro(dados_mes["Movimento Conta Corrente"])],
            ["Saldo calculado", dinheiro(dados_mes["Saldo Calculado"])],
            ["Saldo real do extrato", dinheiro(dados_mes["Saldo Real do Extrato"]) if pd.notna(dados_mes["Saldo Real do Extrato"]) else "N/D"],
            ["Ajuste", dinheiro(dados_mes["Ajuste de Conciliação"]) if pd.notna(dados_mes["Ajuste de Conciliação"]) else "N/D"],
            ["Saldo final / abertura do próximo mês", dinheiro(dados_mes["Saldo Final"])],
        ],
        ["Item", "Valor"], [600, 150]
    ))

    doc.build(story)
    buffer.seek(0)
    return buffer

if pagina == "📄 PDF Mensal":
    st.subheader("📄 PDF Mensal")
    if df_mensal.empty:
        st.warning("Não há dados.")
    else:
        mes_pdf = st.selectbox("Selecione o mês", df_mensal["Mês"].tolist(), index=len(df_mensal)-1)
        dados = df_mensal[df_mensal["Mês"] == mes_pdf].iloc[0]
        df_mes_pdf = lanc[lanc["Mes"] == mes_pdf]
        pdf = gerar_pdf(df_mes_pdf, dados, mes_pdf)

        st.download_button(
            "⬇️ Baixar PDF Mensal",
            data=pdf,
            file_name=f"Relatorio_Mensal_{mes_pdf}.pdf",
            mime="application/pdf",
        )

# ============================================================
# FUNDO
# ============================================================

if pagina == "🏦 Fundo de Reserva":
    st.subheader("🏦 Fundo de Reserva")
    fundo = lanc[lanc["Categoria"] == NOME_FUNDO].copy()
    saldo_fundo_abertura = SALDO_INICIAL_FUNDO
    transferencias = float(fundo[fundo["Tipo"] == "Saída"]["Valor_Absoluto"].sum())
    utilizacoes = float(fundo[fundo["Tipo"] == "Entrada"]["Valor_Absoluto"].sum())
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Saldo inicial em 01/01/2026", dinheiro(saldo_fundo_abertura))
    c2.metric("Transferências para o fundo", dinheiro(transferencias))
    c3.metric("Utilizações / retornos", dinheiro(utilizacoes))
    c4.metric("Saldo acumulado", dinheiro(ultimo_fundo))
    st.caption("O Fundo de Reserva é demonstrado separadamente: transferência para aplicação reduz o caixa corrente, mas não é despesa operacional.")
    if not df_mensal.empty:
        fig_fundo = px.line(df_mensal, x="Mês", y="Fundo Acumulado", markers=True, title="Evolução acumulada do Fundo de Reserva")
        st.plotly_chart(fig_fundo, use_container_width=True)
    if fundo.empty:
        st.info("Nenhuma movimentação de fundo.")
    else:
        extrato_fundo = fundo[["_Data", col_lanc, "Tipo", "_Valor", "Valor_Absoluto", "Categoria"]].copy()
        extrato_fundo = extrato_fundo.rename(columns={"_Data": "Data", col_lanc: "Histórico", "_Valor": "Valor original"})
        st.dataframe(extrato_fundo.sort_values("Data").style.format({"Valor original": dinheiro, "Valor_Absoluto": dinheiro}),
                     use_container_width=True, hide_index=True)

# ============================================================
# SALDO BANCÁRIO
# ============================================================

if pagina == "💳 Saldo Bancário":
    st.subheader("🏦 Saldo Bancário / Transposição")

    st.dataframe(
        df_mensal[
            ["Mês", "Saldo Inicial", "Movimento Conta Corrente",
             "Saldo Calculado", "Saldo Real do Extrato",
             "Ajuste de Conciliação", "Saldo Final", "Data do Saldo Real", "Origem do Saldo"]
        ].style.format({
            "Saldo Inicial": dinheiro,
            "Movimento Conta Corrente": dinheiro,
            "Saldo Calculado": dinheiro,
            "Saldo Real do Extrato": dinheiro,
            "Ajuste de Conciliação": dinheiro,
            "Saldo Final": dinheiro,
        }),
        use_container_width=True,
        hide_index=True,
    )

    st.markdown("### Saldos reais encontrados no extrato")
    st.dataframe(
        saldos_diarios.tail(100).style.format({"Saldo Real": dinheiro}),
        use_container_width=True,
        hide_index=True,
    )

# ============================================================
# OUTRAS ABAS
# ============================================================

if pagina == "👷 Funcionários":
    st.subheader("👷 Funcionários")
    st.dataframe(
        df_filtrado[df_filtrado["Categoria"].str.contains("Salários|Funcionários", case=False, na=False)],
        use_container_width=True, hide_index=True
    )

if pagina == "💡 Consumo":
    st.subheader("💡 Consumo")
    st.dataframe(
        df_filtrado[df_filtrado["Categoria"].str.startswith("Consumo", na=False)],
        use_container_width=True, hide_index=True
    )

if pagina == "🛠️ Manutenção":
    st.subheader("🛠️ Manutenção")
    st.dataframe(
        df_filtrado[df_filtrado["Categoria"].str.contains(
            "Manutenção|Elevadores|Segurança|Obras|Jardinagem|Piscina|Equipamentos",
            case=False, na=False
        )],
        use_container_width=True, hide_index=True
    )

if pagina == "💸 Despesas":
    st.subheader("💸 Despesas operacionais")
    st.dataframe(
        df_filtrado[(df_filtrado["Tipo"] == "Saída") & (df_filtrado["Categoria"] != NOME_FUNDO)],
        use_container_width=True, hide_index=True
    )

if pagina == "🔎 Pesquisa":
    st.subheader("🔎 Pesquisa")
    st.dataframe(
        df_filtrado.sort_values(["_Data", "_Ordem"]),
        use_container_width=True, hide_index=True
    )

if pagina == "🧠 Classificação":
    st.subheader("🧠 Classificação")
    st.dataframe(
        lanc[["Categoria"]].drop_duplicates().sort_values("Categoria"),
        use_container_width=True, hide_index=True
    )

if pagina == "📋 Dados":
    st.subheader("📋 Dados completos")
    st.dataframe(
        df_filtrado.sort_values(["_Data", "_Ordem"]),
        use_container_width=True, hide_index=True
    )

st.markdown("---")
st.caption(
    "San Remo • Gestão Financeira Condominial | Versão 5 | "
    "Saldo real mensal encadeado automaticamente • Sem ajuste fixo de R$ 40.451,52."
)
