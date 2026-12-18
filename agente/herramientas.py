"""Herramientas propias, APIs REST externas y cliente MCP en línea para FacturaTess U4."""
from __future__ import annotations

import asyncio
import concurrent.futures
import csv
import re
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import requests
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from .config import DATOS, MCP_NOMBRE, MCP_URL, var

CLIENTES_CSV = DATOS / "FT_Clientes.csv"
INFO_CSV = DATOS / "FT_Info.csv"
SOLICITUDES_CSV = DATOS / "FT_Solicitudes_U4.csv"

FOLIO_RE = re.compile(r"^FT-\d{4}$", re.IGNORECASE)
TIPOS_SERVICIO_VALIDOS = {"Factura CFDI", "Auditoria Gasto", "Asesoria"}
REGIMENES_VALIDOS = {"RESICO", "PFAE"}
METODOS_PAGO_VALIDOS = {"transferencia", "tarjeta", "cheque", "efectivo"}

# Configuración declarativa del servidor MCP remoto (se muestra en evidencias de Sección 3).
MCP_SERVIDORES = {
    MCP_NOMBRE: {
        "transport": "streamable_http",
        "url": MCP_URL,
    }
}


def _correr_async(coro, timeout: float = 25.0) -> Any:
    """Ejecuta una corrutina desde código síncrono evitando colisiones si ya existe un event loop."""
    try:
        asyncio.get_running_loop()
        con_loop = True
    except RuntimeError:
        con_loop = False

    if not con_loop:
        return asyncio.run(asyncio.wait_for(coro, timeout=timeout))
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(asyncio.wait_for(coro, timeout=timeout))).result(timeout=timeout + 2)


def _primer_error_legible(exc: Exception) -> str:
    """Desenvuelve ExceptionGroup/anyio para reportar la causa real sin stacktraces opacos."""
    if hasattr(exc, "exceptions") and getattr(exc, "exceptions"):
        return _primer_error_legible(exc.exceptions[0])
    return f"{type(exc).__name__}: {exc}"


def _leer_csv(ruta) -> list[dict[str, str]]:
    if not ruta.exists():
        return []
    with ruta.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _normalizar_folio(codigo: str) -> str:
    return (codigo or "").strip().upper()


def _validar_folio(codigo: str) -> tuple[bool, str]:
    folio = _normalizar_folio(codigo)
    if not folio:
        return False, "Error de validación: el código de cliente está vacío. Usa el formato FT-XXXX (ej. FT-1001)."
    if not FOLIO_RE.match(folio):
        return False, f"Error de validación: '{codigo}' no tiene formato válido FT-XXXX (ej. FT-1001)."
    return True, folio


def validar_registro_solicitud(
    codigo_cliente: str,
    tipo_servicio: str,
    monto_mxn: float,
    descripcion: str,
) -> tuple[bool, str, dict[str, Any]]:
    """Valida reglas de negocio para registrar una solicitud CFDI antes de invocar interrupt()."""
    ok_folio, folio_o_err = _validar_folio(codigo_cliente)
    if not ok_folio:
        return False, folio_o_err, {}

    clientes = {_normalizar_folio(c["codigo"]): c for c in _leer_csv(CLIENTES_CSV)}
    cliente = clientes.get(folio_o_err)
    if not cliente:
        return False, f"No existe ningún cliente registrado con el folio {folio_o_err}.", {}

    if cliente.get("estatus", "").strip().lower() != "activo":
        return (
            False,
            f"La cuenta {folio_o_err} ({cliente['nombre']}) tiene estatus '{cliente['estatus']}'. "
            "No es posible registrar solicitudes hasta regularizar el servicio con soporte@facturatess.mx.",
            {},
        )

    tipo_limpio = (tipo_servicio or "").strip()
    mapa_tipos = {t.lower(): t for t in TIPOS_SERVICIO_VALIDOS}
    if tipo_limpio.lower() not in mapa_tipos:
        return (
            False,
            f"Error de validación: tipo_servicio '{tipo_servicio}' inválido. "
            f"Opciones válidas: {', '.join(sorted(TIPOS_SERVICIO_VALIDOS))}.",
            {},
        )
    tipo_norm = mapa_tipos[tipo_limpio.lower()]

    try:
        monto = float(monto_mxn)
    except (TypeError, ValueError):
        return False, f"Error de validación: monto_mxn '{monto_mxn}' no es un número válido.", {}
    if monto <= 0:
        return False, f"Error de validación: el monto debe ser mayor a $0 MXN (recibido: {monto}).", {}

    desc_limpia = (descripcion or "").strip()
    if len(desc_limpia) < 5:
        return False, "Error de validación: la descripción debe tener al menos 5 caracteres.", {}

    prioridad = "Alta" if monto >= 10_000 else ("Baja" if tipo_norm == "Asesoria" else "Media")
    payload = {
        "codigo_cliente": folio_o_err,
        "nombre_cliente": cliente["nombre"],
        "regimen": cliente["regimen"],
        "tipo_servicio": tipo_norm,
        "monto_mxn": round(monto, 2),
        "prioridad": prioridad,
        "descripcion": desc_limpia[:200],
    }
    return True, "OK", payload


def persistir_solicitud_cfdi(datos: dict[str, Any]) -> str:
    """Guarda en datos/FT_Solicitudes_U4.csv únicamente tras aprobación humana."""
    DATOS.mkdir(parents=True, exist_ok=True)
    folio_sol = f"SOL-{uuid.uuid4().hex[:6].upper()}"
    campos = [
        "folio_solicitud",
        "fecha",
        "codigo_cliente",
        "nombre_cliente",
        "regimen",
        "tipo_servicio",
        "monto_mxn",
        "prioridad",
        "descripcion",
        "estatus_aprobacion",
    ]
    nuevo = not SOLICITUDES_CSV.exists()
    with SOLICITUDES_CSV.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=campos)
        if nuevo:
            writer.writeheader()
        writer.writerow(
            {
                "folio_solicitud": folio_sol,
                "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                **datos,
                "estatus_aprobacion": "Aprobada_Humano",
            }
        )
    return folio_sol


def descubrir_herramientas_mcp(timeout: float = 20.0) -> dict[str, Any]:
    """Conecta con el servidor MCP en línea configurado y devuelve su catálogo de herramientas."""
    from langchain_mcp_adapters.client import MultiServerMCPClient

    async def _listar():
        cliente = MultiServerMCPClient(MCP_SERVIDORES)
        tools = await cliente.get_tools()
        return [
            {
                "nombre": t.name,
                "descripcion": (t.description or "").strip()[:160],
                "argumentos": list((getattr(t, "args", {}) or {}).keys()),
            }
            for t in tools
        ]

    try:
        lista = _correr_async(_listar(), timeout=timeout)
        return {"ok": True, "url": MCP_URL, "herramientas": lista}
    except Exception as e:
        return {"ok": False, "url": MCP_URL, "error": _primer_error_legible(e), "herramientas": []}


# ---------------- Esquemas de entrada (Pydantic) para herramientas ----------------
class EsquemaCliente(BaseModel):
    codigo_cliente: str = Field(..., description="Folio único del cliente en formato FT-XXXX, por ejemplo FT-1001.")


class EsquemaCalculoFiscal(BaseModel):
    regimen: str = Field(..., description="Régimen fiscal del contribuyente: 'RESICO' o 'PFAE'.")
    monto_mxn: float = Field(..., description="Importe subtotal de la operación en pesos mexicanos (> 0).")
    metodo_pago: str = Field(..., description="Método de pago: 'transferencia', 'tarjeta', 'cheque' o 'efectivo'.")
    es_gasolina: bool = Field(default=False, description="True si el gasto corresponde a compra de combustible.")
    receptor_persona_moral: bool = Field(
        default=True,
        description="True cuando la factura se emite a una Persona Moral (empresa) para calcular retenciones.",
    )


class EsquemaRegistroCFDI(BaseModel):
    codigo_cliente: str = Field(..., description="Folio del cliente activo en formato FT-XXXX.")
    tipo_servicio: str = Field(..., description="Debe ser exactamente: 'Factura CFDI', 'Auditoria Gasto' o 'Asesoria'.")
    monto_mxn: float = Field(..., description="Monto de la solicitud en MXN mayor a cero.")
    descripcion: str = Field(..., description="Descripción clara del concepto o solicitud (mínimo 5 caracteres).")


class EsquemaFestivos(BaseModel):
    anio: int = Field(..., description="Año a consultar entre 2000 y 2035, por ejemplo 2026.")
    mes: int = Field(default=0, description="Mes numérico 1..12 para revisar vencimiento del día 17, o 0 para todo el año.")


class EsquemaTipoCambio(BaseModel):
    monto_usd: float = Field(default=1.0, description="Cantidad en dólares estadounidenses (USD) a convertir a MXN.")


class EsquemaConsultaMCP(BaseModel):
    consulta: str = Field(..., description="Pregunta técnica o búsqueda documental sobre CFDI 4.0, SAT, FacturAPI o librerías fiscales para el servidor MCP en línea.")
    repositorio: str = Field(
        default="/websites/cfdiutils_readthedocs_io_es",
        description="ID de biblioteca Context7 o repositorio (ej. '/websites/cfdiutils_readthedocs_io_es' o '/websites/deepwiki_sat-cfdi_python-satcfdi').",
    )


# ---------------- Definición de herramientas del agente ----------------
@tool(args_schema=EsquemaCliente)
def consultar_cliente_y_regimen(codigo_cliente: str) -> str:
    """Consulta en FT_Clientes.csv el nombre, régimen fiscal (RESICO/PFAE), plan contratado y estatus de un folio FT-XXXX."""
    ok, folio_o_err = _validar_folio(codigo_cliente)
    if not ok:
        return folio_o_err

    for fila in _leer_csv(CLIENTES_CSV):
        if _normalizar_folio(fila["codigo"]) == folio_o_err:
            return (
                f"Cliente {fila['codigo']}: {fila['nombre']} | Régimen: {fila['regimen']} | "
                f"Plan: {fila['plan']} | Estatus: {fila['estatus']}"
            )
    return f"Folio {folio_o_err} no encontrado en el padrón de clientes FacturaTess."


@tool
def consultar_info_fiscal(tema: str) -> str:
    """Busca políticas y reglas de FacturaTess en FT_Info.csv. Temas válidos: planes, resico, retenciones, deducibles, gasolina, declaracion, cfdi, contacto."""
    q = (tema or "").strip().lower()
    if len(q) < 2:
        return "Error de validación: indica un tema o palabra clave válida (ej. 'planes', 'gasolina', 'resico')."

    filas = _leer_csv(INFO_CSV)
    exacto = [f for f in filas if f["tema"].strip().lower() == q]
    if exacto:
        return f"[{exacto[0]['tema']}] {exacto[0]['respuesta']}"

    parciales = [f for f in filas if q in f["tema"].lower() or q in f["respuesta"].lower()]
    if parciales:
        return "\n".join(f"[{f['tema']}] {f['respuesta']}" for f in parciales[:3])

    palabras = [p for p in re.findall(r"[a-zñáéíóú0-9]+", q) if len(p) >= 4]
    coincidencias = [
        f for f in filas if any(p in f["tema"].lower() or p in f["respuesta"].lower() for p in palabras)
    ]
    if coincidencias:
        return "\n".join(f"[{f['tema']}] {f['respuesta']}" for f in coincidencias[:3])

    temas = ", ".join(f["tema"] for f in filas)
    return f"No hay información sobre '{tema}' en FT_Info.csv. Temas disponibles: {temas}."


@tool(args_schema=EsquemaCalculoFiscal)
def calcular_retenciones_y_deducibilidad(
    regimen: str,
    monto_mxn: float,
    metodo_pago: str,
    es_gasolina: bool = False,
    receptor_persona_moral: bool = True,
) -> str:
    """SIEMPRE que el usuario pida calcular retenciones (ISR/IVA en RESICO hacia Persona Moral) o evaluar deducibilidad (efectivo > $2,000 / gasolina), llama OBLIGATORIAMENTE esta herramienta determinista; nunca calcules cifras mentalmente sin ejecutarla."""
    reg_norm = (regimen or "").strip().upper()
    if reg_norm not in REGIMENES_VALIDOS:
        return f"Error de validación: régimen '{regimen}' inválido. Debe ser RESICO o PFAE."

    met_norm = (metodo_pago or "").strip().lower()
    if met_norm not in METODOS_PAGO_VALIDOS:
        return f"Error de validación: método '{metodo_pago}' inválido. Usa: transferencia, tarjeta, cheque o efectivo."

    try:
        subtotal = float(monto_mxn)
    except (TypeError, ValueError):
        return f"Error de validación: monto_mxn '{monto_mxn}' no es numérico."
    if subtotal <= 0 or subtotal > 50_000_000:
        return f"Error de validación: monto_mxn ({subtotal}) fuera de rango permitido (0 < monto <= 50,000,000)."

    deducible = True
    reglas: list[str] = []
    if es_gasolina and met_norm == "efectivo":
        deducible = False
        reglas.append("NO deducible: la gasolina pagada en efectivo nunca es deducible sin importar el monto.")
    elif met_norm == "efectivo" and subtotal > 2000:
        deducible = False
        reglas.append("NO deducible: todo gasto mayor a $2,000 MXN pagado en efectivo incumple requisito fiscal SAT.")
    else:
        reglas.append("Cumple regla de medio de pago (requiere CFDI 4.0 vigente y ser estrictamente indispensable).")

    iva = round(subtotal * 0.16, 2)
    ret_isr = round(subtotal * 0.0125, 2) if (reg_norm == "RESICO" and receptor_persona_moral) else 0.0
    ret_iva = round(iva * (2 / 3), 2) if (reg_norm == "RESICO" and receptor_persona_moral) else 0.0
    neto = round(subtotal + iva - ret_isr - ret_iva, 2)

    return (
        f"Régimen: {reg_norm} | Subtotal: ${subtotal:,.2f} MXN | IVA 16%: ${iva:,.2f} | "
        f"Retención ISR (1.25%): ${ret_isr:,.2f} | Retención IVA (10.667%): ${ret_iva:,.2f} | "
        f"Total neto estimado: ${neto:,.2f} MXN | Deducibilidad gasto: {'DEDUCIBLE' if deducible else 'NO DEDUCIBLE'} "
        f"({'; '.join(reglas)})"
    )


@tool(args_schema=EsquemaRegistroCFDI)
def registrar_solicitud_cfdi(
    codigo_cliente: str,
    tipo_servicio: str,
    monto_mxn: float,
    descripcion: str,
) -> str:
    """Prepara y solicita confirmación humana (Nivel 3) para registrar Factura CFDI, Auditoria Gasto o Asesoria. IMPORTANTE: Úsala ÚNICAMENTE DESPUÉS de verificar el folio con consultar_cliente_y_regimen y, si el usuario pidió calcular retenciones o deducibilidad, DESPUÉS de llamar a calcular_retenciones_y_deducibilidad."""
    ok, msg, payload = validar_registro_solicitud(codigo_cliente, tipo_servicio, monto_mxn, descripcion)
    if not ok:
        return msg
    folio_sol = persistir_solicitud_cfdi(payload)
    return (
        f"Solicitud aprobada y guardada exitosamente ({folio_sol}) para {payload['codigo_cliente']} "
        f"({payload['nombre_cliente']}): {payload['tipo_servicio']} por ${payload['monto_mxn']:,.2f} MXN "
        f"[Prioridad: {payload['prioridad']}]."
    )


@tool(args_schema=EsquemaFestivos)
def consultar_dias_festivos_mx(anio: int, mes: int = 0) -> str:
    """Consulta la API REST externa Nager.Date para verificar días festivos oficiales en México y determinar cuándo vence la declaración del día 17."""
    try:
        anio_int = int(anio)
        mes_int = int(mes)
    except (TypeError, ValueError):
        return "Error de validación: año y mes deben ser números enteros."

    if not (2000 <= anio_int <= 2035):
        return f"Error de validación: año {anio_int} fuera de rango (2000–2035)."
    if not (0 <= mes_int <= 12):
        return f"Error de validación: mes {mes_int} inválido (usa 1–12, o 0 para todo el año)."

    base_url = var("HOLIDAY_API_URL", f"https://date.nager.at/api/v3/PublicHolidays/{anio_int}/MX")
    if "{anio}" in base_url:
        url = base_url.format(anio=anio_int)
    else:
        url = base_url

    ultimo_err = ""
    for intento in range(1, 3):
        try:
            resp = requests.get(url, timeout=8)
            if resp.status_code != 200:
                ultimo_err = f"HTTP {resp.status_code} desde {url}"
                time.sleep(0.8 * intento)
                continue
            festivos = resp.json()
            if not isinstance(festivos, list):
                return "Error de servicio externo: respuesta inesperada del calendario de festivos."

            mapa_festivos = {f["date"]: f.get("localName") or f.get("name", "Festivo oficial") for f in festivos}
            if mes_int == 0:
                lista = [f"- {d}: {nom}" for d, nom in sorted(mapa_festivos.items())[:10]]
                return f"Días festivos oficiales en México ({anio_int}):\n" + "\n".join(lista)

            en_mes = [f"- {d}: {nom}" for d, nom in sorted(mapa_festivos.items()) if int(d.split("-")[1]) == mes_int]
            dia_17 = date(anio_int, mes_int, 17)
            limite = dia_17
            motivos: list[str] = []
            while limite.weekday() >= 5 or limite.isoformat() in mapa_festivos:
                iso = limite.isoformat()
                if iso in mapa_festivos:
                    motivos.append(f"{iso} es festivo ({mapa_festivos[iso]})")
                else:
                    motivos.append(f"{iso} es fin de semana")
                limite += timedelta(days=1)

            detalle_mes = "\n".join(en_mes) if en_mes else "Sin festivos oficiales en ese mes."
            extra = (
                f"El día 17 ({dia_17.isoformat()}) se recorre al siguiente día hábil: {limite.isoformat()} "
                f"({'; '.join(motivos)})."
                if limite != dia_17
                else f"El día 17 ({dia_17.isoformat()}) es día hábil normal."
            )
            return f"Festivos MX {anio_int}-{mes_int:02d}:\n{detalle_mes}\nVencimiento SAT día 17: {extra}"
        except requests.RequestException as e:
            ultimo_err = f"{type(e).__name__}: {e}"
            if intento < 2:
                time.sleep(0.8 * intento)

    return (
        f"Servicio externo no disponible (tras 2 intentos: {ultimo_err}). "
        "No inventes fechas ni días de la semana; sugiere verificar directamente en el portal del SAT o con soporte@facturatess.mx."
    )


@tool(args_schema=EsquemaTipoCambio)
def consultar_tipo_cambio_mxn(monto_usd: float = 1.0) -> str:
    """Consulta la API REST pública Frankfurter para obtener el tipo de cambio oficial USD->MXN del día y convertir un importe."""
    try:
        usd = float(monto_usd)
    except (TypeError, ValueError):
        return f"Error de validación: monto_usd '{monto_usd}' debe ser numérico."
    if usd <= 0 or usd > 10_000_000:
        return f"Error de validación: monto_usd ({usd}) fuera de rango (0 < monto <= 10,000,000)."

    url = var("FX_API_URL", "https://api.frankfurter.app/latest?from=USD&to=MXN")
    ultimo_err = ""
    for intento in range(1, 3):
        try:
            resp = requests.get(url, timeout=8)
            if resp.status_code != 200:
                ultimo_err = f"HTTP {resp.status_code}"
                time.sleep(0.8 * intento)
                continue
            data = resp.json()
            tasa = float(data["rates"]["MXN"])
            total_mxn = round(usd * tasa, 2)
            return (
                f"Tipo de cambio USD->MXN (fecha {data.get('date', 'hoy')}, fuente Frankfurter): "
                f"1 USD = {tasa:.4f} MXN | ${usd:,.2f} USD equivalen a ${total_mxn:,.2f} MXN."
            )
        except Exception as e:
            ultimo_err = f"{type(e).__name__}: {e}"
            if intento < 2:
                time.sleep(0.8 * intento)

    return f"No fue posible consultar el tipo de cambio en línea ({ultimo_err}). Verifica nuevamente más tarde."


@tool(args_schema=EsquemaConsultaMCP)
def consultar_documentacion_mcp(consulta: str, repositorio: str = "/websites/cfdiutils_readthedocs_io_es") -> str:
    """Consulta el servidor MCP en línea (Context7 Streamable HTTP) sobre documentación técnica de CFDI 4.0, python-satcfdi o FacturAPI."""
    q = (consulta or "").strip()
    if len(q) < 4:
        return "Error de validación: escribe una consulta técnica de al menos 4 caracteres para el servidor MCP."

    from langchain_mcp_adapters.client import MultiServerMCPClient

    async def _llamar():
        cliente = MultiServerMCPClient(MCP_SERVIDORES)
        tools = await cliente.get_tools()
        if not tools:
            return {"ok": False, "error": "El servidor MCP en línea no devolvió herramientas."}

        nombres = {t.name: t for t in tools}
        if "query-docs" in nombres:
            lib = (repositorio or "/websites/cfdiutils_readthedocs_io_es").strip()
            if not lib.startswith("/"):
                lib = "/websites/cfdiutils_readthedocs_io_es"
            elegida = nombres["query-docs"]
            res = await elegida.ainvoke({"libraryId": lib, "query": q})
        elif "ask_wiki_question" in nombres:
            elegida = nombres["ask_wiki_question"]
            res = await elegida.ainvoke({"repoName": (repositorio or "langchain-ai/langgraph").strip(), "question": q})
        else:
            elegida = next((t for t in tools if "search" in t.name), tools[0])
            primer_arg = next(iter((getattr(elegida, "args", {}) or {}).keys()), "query")
            res = await elegida.ainvoke({primer_arg: q})

        if isinstance(res, list):
            texto = "\n".join(str(x.get("text", x) if isinstance(x, dict) else x) for x in res)
        else:
            texto = str(res)
        return {"ok": True, "herramienta_mcp": elegida.name, "texto": texto.strip()[:1800]}

    ultimo_err = ""
    for intento in range(1, 3):
        try:
            salida = _correr_async(_llamar(), timeout=25.0)
            if salida["ok"]:
                return f"[MCP en línea · {MCP_URL} · {salida['herramienta_mcp']}]\n{salida['texto']}"
            ultimo_err = salida["error"]
        except Exception as e:
            ultimo_err = _primer_error_legible(e)
            if intento < 2:
                time.sleep(1.0 * intento)

    return f"Servidor MCP en línea temporalmente no disponible tras 2 intentos ({ultimo_err})."


def crear_herramienta_memoria_larga(store, get_cliente_sesion):
    """Crea la herramienta ligada al SqliteStore para guardar preferencias entre sesiones."""

    @tool
    def guardar_preferencia_cliente(codigo_cliente: str, clave: str, valor: str) -> str:
        """Guarda en memoria de largo plazo (SqliteStore) una preferencia fiscal estable del cliente (ej. uso_cfdi, moneda_habitual, correo_preferido)."""
        ok, folio_o_err = _validar_folio(codigo_cliente)
        if not ok:
            return folio_o_err
        k = (clave or "").strip().lower().replace(" ", "_")
        v = (valor or "").strip()
        if not k or not v or len(k) > 40 or len(v) > 200:
            return "Error de validación: clave (1-40 chars) y valor (1-200 chars) son obligatorios."
        if store is None:
            return "Memoria de largo plazo no disponible en este contexto."
        store.put(("cliente", folio_o_err), k, {"valor": v, "actualizado": datetime.now().isoformat(timespec="seconds")})
        return f"Preferencia guardada en memoria persistente para {folio_o_err}: {k} = {v}"

    return guardar_preferencia_cliente


HERRAMIENTAS_BASE = [
    consultar_cliente_y_regimen,
    consultar_info_fiscal,
    calcular_retenciones_y_deducibilidad,
    registrar_solicitud_cfdi,
    consultar_dias_festivos_mx,
    consultar_tipo_cambio_mxn,
    consultar_documentacion_mcp,
]
