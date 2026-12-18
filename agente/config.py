"""Configuración central de FacturaTess U4: variables de entorno, modelo Gemini y LangSmith."""
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI

RAIZ = Path(__file__).resolve().parent.parent
DATOS = RAIZ / "datos"
PRUEBAS = RAIZ / "pruebas"
EVIDENCIAS = RAIZ / "evidencias"

load_dotenv(RAIZ / ".env")


def var(nombre: str, default: str = "") -> str:
    """Lee una variable de entorno limpia sin espacios laterales."""
    return os.getenv(nombre, default).strip()


def obtener_api_key() -> str:
    """Acepta LLM_API_KEY (estilo prácticas) o GEMINI_API_KEY (estándar Google)."""
    return var("LLM_API_KEY") or var("GEMINI_API_KEY")


def configurar_entorno() -> None:
    """Prepara las variables de LangSmith si hay llave configurada."""
    os.environ.setdefault("LANGSMITH_PROJECT", var("LANGSMITH_PROJECT", "facturatess-u4"))
    os.environ.setdefault("LANGSMITH_ENDPOINT", var("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com"))
    langsmith_key = var("LANGSMITH_API_KEY")
    tracing = var("LANGSMITH_TRACING", "false").lower() == "true" and bool(langsmith_key)
    os.environ["LANGSMITH_TRACING"] = "true" if tracing else "false"


configurar_entorno()

CHAT_MODEL = var("CHAT_MODEL", "gemini-3.1-flash-lite")
MODELO_RESPALDO = var("MODELO_RESPALDO", "gemini-2.5-flash")
MODELO_RESPALDO_2 = var("MODELO_RESPALDO_2", "gemini-2.5-flash-lite")
MCP_URL = var("MCP_URL", "https://mcp.context7.com/mcp")
MCP_NOMBRE = var("MCP_NOMBRE", "context7")
MAX_PASOS = int(var("MAX_PASOS", "8"))

# Freno de velocidad compartido para respetar el nivel gratuito (<= 12 llamadas/min).
LIMITE_LLAMADAS = InMemoryRateLimiter(
    requests_per_second=12 / 60,
    check_every_n_seconds=0.1,
    max_bucket_size=2,
)


def langsmith_activo() -> bool:
    """Indica si el trazado hacia LangSmith está encendido y tiene llave."""
    return os.environ.get("LANGSMITH_TRACING") == "true" and bool(var("LANGSMITH_API_KEY"))


def crear_llm(modelo: str | None = None, con_respaldo: bool = True):
    """Construye el modelo Gemini desde variables de entorno, sin llaves en código."""
    api_key = obtener_api_key()
    if not api_key:
        raise RuntimeError(
            "Falta LLM_API_KEY (o GEMINI_API_KEY) en tu archivo .env. "
            "Copia env_example.txt como .env y pega tu llave gratuita de Google AI Studio."
        )
    principal = ChatGoogleGenerativeAI(
        model=modelo or CHAT_MODEL,
        google_api_key=api_key,
        temperature=0,
        max_retries=3,
        rate_limiter=LIMITE_LLAMADAS,
    )
    if not con_respaldo or (modelo and modelo != CHAT_MODEL):
        return principal
    respaldo_1 = ChatGoogleGenerativeAI(
        model=MODELO_RESPALDO,
        google_api_key=api_key,
        temperature=0,
        max_retries=2,
        rate_limiter=LIMITE_LLAMADAS,
    )
    respaldo_2 = ChatGoogleGenerativeAI(
        model=MODELO_RESPALDO_2,
        google_api_key=api_key,
        temperature=0,
        max_retries=2,
        rate_limiter=LIMITE_LLAMADAS,
    )
    return principal.with_fallbacks([respaldo_1, respaldo_2])
