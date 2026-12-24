import streamlit as st


def aplicar_tema_saas() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

        /* Tipografia limpa sem afetar ícones Material do Streamlit */
        html, body, .stApp, .stMarkdown, .stTextInput input, .stTextArea textarea,
        .stSelectbox, .stButton button, [data-testid="stMetric"] {
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
        }

        /* Remove cara de protótipo (botão Deploy e rodapé) */
        .stDeployButton, #MainMenu, footer {
            display: none !important;
        }
        [data-testid="stHeader"] {
            background-color: rgba(248, 250, 252, 0.85);
            backdrop-filter: blur(8px);
        }

        /* Espaçamento e largura confortável */
        .block-container {
            padding-top: 2rem !important;
            padding-bottom: 3rem !important;
            max-width: 1220px;
        }

        /* Títulos mais nítidos */
        h1 {
            font-weight: 700 !important;
            letter-spacing: -0.025em !important;
            color: #0F172A !important;
            font-size: 1.9rem !important;
        }
        h2, h3 {
            font-weight: 600 !important;
            letter-spacing: -0.015em !important;
            color: #1E293B !important;
        }

        /* Sidebar limpa com divisória sutil */
        [data-testid="stSidebar"] {
            background-color: #FFFFFF;
            border-right: 1px solid #E2E8F0;
        }
        [data-testid="stSidebar"] > div:first-child {
            padding-top: 1.5rem;
        }

        /* Abas em formato pill moderno */
        .stTabs [data-baseweb="tab-list"] {
            gap: 6px;
            background-color: #EEF2F6;
            padding: 6px;
            border-radius: 12px;
            border: 1px solid #E2E8F0;
            margin-bottom: 1.25rem;
        }
        .stTabs [data-baseweb="tab"] {
            height: 40px;
            border-radius: 8px;
            padding: 0 16px;
            font-weight: 500;
            font-size: 0.92rem;
            color: #475569;
            background-color: transparent;
            border: none !important;
            transition: all 0.15s ease;
        }
        .stTabs [data-baseweb="tab"]:hover {
            color: #0F172A;
            background-color: rgba(255, 255, 255, 0.6);
        }
        .stTabs [aria-selected="true"] {
            background-color: #FFFFFF !important;
            color: #0F172A !important;
            font-weight: 600 !important;
            box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
        }
        .stTabs [data-baseweb="tab-highlight"] {
            display: none !important;
        }

        /* Botões modernos */
        .stButton > button, .stFormSubmitButton > button {
            border-radius: 8px !important;
            font-weight: 500 !important;
            padding: 0.45rem 1rem !important;
            transition: all 0.15s ease !important;
            border: 1px solid #CBD5E1;
            background-color: #FFFFFF;
            color: #1E293B;
        }
        .stButton > button:hover, .stFormSubmitButton > button:hover {
            border-color: #2563EB !important;
            color: #2563EB !important;
            background-color: #EFF6FF !important;
        }
        .stButton > button[kind="primary"],
        .stFormSubmitButton > button[kind="primary"] {
            background: linear-gradient(135deg, #2563EB 0%, #1D4ED8 100%) !important;
            border: none !important;
            color: #FFFFFF !important;
            box-shadow: 0 2px 6px rgba(37, 99, 235, 0.25);
        }
        .stButton > button[kind="primary"]:hover,
        .stFormSubmitButton > button[kind="primary"]:hover {
            box-shadow: 0 4px 12px rgba(37, 99, 235, 0.35);
            transform: translateY(-1px);
            color: #FFFFFF !important;
        }

        /* Cards: métricas, formulários, containers com borda e expanders */
        [data-testid="stMetric"],
        [data-testid="stForm"],
        [data-testid="stVerticalBlockBorderWrapper"] {
            background-color: #FFFFFF;
            border: 1px solid #E2E8F0 !important;
            border-radius: 12px !important;
            box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
        }
        [data-testid="stMetric"] {
            padding: 16px 20px;
        }
        [data-testid="stMetricLabel"] {
            color: #64748B !important;
            font-size: 0.85rem !important;
            font-weight: 500 !important;
        }
        [data-testid="stMetricValue"] {
            color: #0F172A !important;
            font-weight: 700 !important;
        }
        [data-testid="stExpander"] {
            background-color: #FFFFFF;
            border: 1px solid #E2E8F0 !important;
            border-radius: 12px !important;
            overflow: hidden;
        }

        /* Inputs, selects, alertas e mensagens do chat */
        .stTextInput input, .stTextArea textarea, [data-baseweb="select"] > div {
            border-radius: 8px !important;
            border-color: #CBD5E1 !important;
        }
        .stTextInput input:focus, .stTextArea textarea:focus {
            border-color: #2563EB !important;
            box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.15) !important;
        }
        [data-testid="stAlert"] {
            border-radius: 10px !important;
            border: 1px solid rgba(15, 23, 42, 0.08);
        }
        [data-testid="stChatMessage"] {
            background-color: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 12px;
            padding: 12px 16px;
            margin-bottom: 8px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
