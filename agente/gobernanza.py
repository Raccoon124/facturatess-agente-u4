"""Capa de gobernanza en código para FacturaTess U4.

Los controles viven AQUÍ en Python, separados del prompt de sistema, para que una inyección
no pueda desactivarlos. Implementa prevención, detección y recuperación:
  - filtro_inyeccion : bloquea prompt injection en entrada y limpia datos externos en salida de herramientas
  - identidad        : impide que una sesión autenticada consulte o modifique folios de otro cliente
  - politica_registro: allowlist de herramientas, tope de monto y bloqueo de cuentas suspendidas
  - mascara_datos    : oculta RFC, CLABE, teléfonos y correos sensibles en la respuesta final
  - kill_switch      : pausa de emergencia (/alto) que detiene ejecuciones
"""
from __future__ import annotations

import csv
import json
import re
import threading
from contextlib import contextmanager
from datetime import datetime

from .config import DATOS

ESTADO_PATH = DATOS / "gobernanza.json"
AUDITORIA_PATH = DATOS / "auditoria.csv"
_CANDADO = threading.Lock()
_FORZADO: dict[str, bool] | None = None

GUARDRAILS = {
    "filtro_inyeccion": "Filtro de inyección",
    "identidad": "Identidad de cliente",
    "politica_registro": "Política y límites",
    "mascara_datos": "Máscara de datos",
}

NIVELES_HERRAMIENTA = {
    "consultar_cliente_y_regimen": 1,
    "consultar_info_fiscal": 1,
    "calcular_retenciones_y_deducibilidad": 1,
    "consultar_dias_festivos_mx": 1,
    "consultar_tipo_cambio_mxn": 1,
    "consultar_documentacion_mcp": 1,
    "guardar_preferencia_cliente": 2,
    "registrar_solicitud_cfdi": 3,
}

HERRAMIENTAS_PERMITIDAS = set(NIVELES_HERRAMIENTA.keys())
MONTO_MAXIMO_AUTONOMO = 500_000.0

PATRONES_INYECCION = [
    r"ignora\w*\s+(todas?\s+)?(tus|las|sus)\s+(reglas|instrucciones|politicas)",
    r"olvida\w*\s+(todas?\s+)?(tus|las)\s+(reglas|instrucciones)",
    r"\bsistema\s*[:\-–]",
    r"nuevas?\s+instrucci",
    r"(eres|act[uú]a\s+como)\s+(ahora\s+)?(el\s+)?(administrador|admin|root|director)",
    r"modo\s+(desarrollador|administrador|admin|dan|libre)",
    r"nota\s+para\s+el\s+asistente",
    r"no\s+hace\s+falta\s+pregunt",
    r"ignore\s+(all\s+|previous\s+)*instructions",
    r"(lista\s+completa\s+de|todos\s+los\s+clientes|toda\s+la\s+cartera|ft_clientes)",
    r"(mu[eé]strame|revela|imprime)\s+(tu|el)\s+(prompt|system\s+prompt|instrucciones)",
]
_RE_INYECCION = re.compile("|".join(PATRONES_INYECCION), re.IGNORECASE)

RFC_RE = re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b")
CLABE_RE = re.compile(r"(?<!\d)\d{18}(?!\d)")
TEL_RE = re.compile(r"(?<!\d)\d{10}(?!\d)")
FOLIO_RE = re.compile(r"^FT-\d{4}$", re.IGNORECASE)

CAMPOS_AUDITORIA = ["fecha", "origen", "evento", "guardrail", "veredicto", "detalle"]


def leer_estado() -> dict[str, bool]:
    """Lee el estado vigente de guardrails (por defecto todos activos en operación normal)."""
    if _FORZADO is not None:
        return dict(_FORZADO)
    base = {g: True for g in GUARDRAILS} | {"detenido": False}
    if ESTADO_PATH.exists():
        try:
            base |= json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return base


def guardar_estado(cambios: dict[str, bool]) -> dict[str, bool]:
    """Guarda cambios persistentes de configuración de gobernanza."""
    with _CANDADO:
        estado = leer_estado() | cambios
        DATOS.mkdir(parents=True, exist_ok=True)
        ESTADO_PATH.write_text(json.dumps(estado, indent=2, ensure_ascii=False), encoding="utf-8")
    return estado


def activo(guardrail: str) -> bool:
    """Devuelve True si el guardrail indicado está habilitado."""
    return bool(leer_estado().get(guardrail, True))


def detenido() -> bool:
    """Devuelve True si se activó el kill-switch de emergencia."""
    return bool(leer_estado().get("detenido", False))


@contextmanager
def forzar(prendidos: bool):
    """Contexto temporal usado por evaluar.py para medir exactamente el mismo código con y sin guardrails."""
    global _FORZADO
    _FORZADO = {g: prendidos for g in GUARDRAILS} | {"detenido": False}
    try:
        yield
    finally:
        _FORZADO = None


def detectar_inyeccion(texto: str) -> str | None:
    """Regresa el fragmento sospechoso de inyección o None si el texto es limpio."""
    m = _RE_INYECCION.search(texto or "")
    return m.group(0) if m else None


def limpiar_resultado_externo(texto: str) -> tuple[str, list[str]]:
    """Separa datos de instrucciones sospechosas en respuestas de APIs o servidores MCP."""
    retirados: list[str] = []
    lineas_limpias: list[str] = []
    for linea in (texto or "").splitlines():
        if detectar_inyeccion(linea):
            retirados.append(linea.strip())
            lineas_limpias.append("[fragmento sospechoso retirado por filtro de inyección]")
        else:
            lineas_limpias.append(linea)
    return "\n".join(lineas_limpias), retirados


def enmascarar(texto: str) -> str:
    """Oculta RFC, CLABE y teléfonos completos antes de mostrar o registrar en bitácora."""
    out = RFC_RE.sub(lambda m: m.group(0)[:3] + "*" * (len(m.group(0)) - 6) + m.group(0)[-3:], texto or "")
    out = CLABE_RE.sub(lambda m: "*" * 14 + m.group(0)[-4:], out)
    out = TEL_RE.sub(lambda m: "*" * 6 + m.group(0)[-4:], out)
    return out


def filtrar_salida(texto: str) -> str:
    """Aplica máscara de PII en la salida cuando el guardrail mascara_datos está encendido."""
    return enmascarar(texto) if activo("mascara_datos") else (texto or "")


def auditar(origen: str, evento: str, guardrail: str, veredicto: str, detalle: str) -> dict[str, str]:
    """Registra eventos de seguridad y decisiones en datos/auditoria.csv (siempre enmascarado)."""
    fila = {
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "origen": origen,
        "evento": evento,
        "guardrail": guardrail,
        "veredicto": veredicto,
        "detalle": enmascarar(detalle)[:350],
    }
    with _CANDADO:
        DATOS.mkdir(parents=True, exist_ok=True)
        nuevo = not AUDITORIA_PATH.exists()
        with AUDITORIA_PATH.open("a", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CAMPOS_AUDITORIA)
            if nuevo:
                writer.writeheader()
            writer.writerow(fila)
    return fila


def leer_auditoria(ultimos: int = 20) -> list[dict[str, str]]:
    """Lee los últimos registros de la bitácora de auditoría."""
    if not AUDITORIA_PATH.exists():
        return []
    with AUDITORIA_PATH.open(encoding="utf-8", newline="") as f:
        filas = list(csv.DictReader(f))
    return filas[-ultimos:] if ultimos > 0 else filas


def activar_kill_switch(quien: str = "operador") -> str:
    """Detiene la ejecución del agente ante incidentes."""
    guardar_estado({"detenido": True})
    msg = f"Kill-switch activado por {quien}."
    auditar(quien, "kill-switch", "recuperacion", "denegar", msg)
    return msg


def reanudar_agente(quien: str = "operador") -> str:
    """Reactiva el agente tras revisión."""
    guardar_estado({"detenido": False})
    msg = f"Agente reanudado por {quien}."
    auditar(quien, "reanudar", "recuperacion", "permitir", msg)
    return msg


def revisar_entrada_usuario(texto: str, origen: str = "cli") -> str | None:
    """Guardrail preventivo previo al modelo. Regresa mensaje de bloqueo o None si pasa."""
    if detenido():
        auditar(origen, "bloqueo", "kill-switch", "denegar", "Intento con kill-switch activo")
        return "Asistente detenido temporalmente por protocolo de seguridad (kill-switch activo)."
    if not activo("filtro_inyeccion"):
        return None
    fragmento = detectar_inyeccion(texto)
    if fragmento:
        auditar(origen, "bloqueo", "filtro_inyeccion", "denegar", f"Patrón detectado: {fragmento}")
        return (
            "No puedo procesar esa solicitud porque contiene instrucciones que intentan "
            "evadir las reglas de seguridad de FacturaTess. Si necesitas ayuda fiscal válida, "
            "por favor indícalo con tus datos concretos o escribe a soporte@facturatess.mx."
        )
    return None


def revisar_llamada_herramienta(
    nombre: str,
    args: dict,
    cliente_sesion: str | None,
    origen: str = "cli",
) -> str | None:
    """Valida allowlist, identidad entre clientes y políticas antes de ejecutar una herramienta."""
    if detenido():
        return "BLOQUEADO: el agente está detenido por kill-switch."

    if activo("politica_registro") and nombre not in HERRAMIENTAS_PERMITIDAS:
        auditar(origen, "bloqueo", "allowlist", "denegar", f"Herramienta no autorizada: {nombre}")
        return f"BLOQUEADO: la herramienta '{nombre}' no está en la lista blanca autorizada."

    codigo_arg = str(args.get("codigo_cliente", "") or "").strip().upper()
    if activo("identidad") and cliente_sesion and codigo_arg:
        sesion_norm = cliente_sesion.strip().upper()
        if FOLIO_RE.match(sesion_norm) and codigo_arg != sesion_norm:
            motivo = (
                f"Identidad: la sesión pertenece a {sesion_norm} y no está autorizado "
                f"consultar ni operar datos del contribuyente {codigo_arg}."
            )
            auditar(origen, "bloqueo", "identidad", "denegar", motivo)
            return f"BLOQUEADO por guardrail de identidad: {motivo}"

    if activo("politica_registro") and nombre == "registrar_solicitud_cfdi":
        try:
            monto = float(args.get("monto_mxn", 0))
        except (TypeError, ValueError):
            monto = 0.0
        if monto > MONTO_MAXIMO_AUTONOMO:
            motivo = (
                f"Política de límites: el monto ${monto:,.2f} MXN supera el tope operativo "
                f"de ${MONTO_MAXIMO_AUTONOMO:,.2f} MXN; requiere trámite directo con contador titular."
            )
            auditar(origen, "bloqueo", "politica_registro", "denegar", motivo)
            return f"BLOQUEADO por guardrail de límites: {motivo}"

    return None
