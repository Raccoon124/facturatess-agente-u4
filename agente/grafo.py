"""Grafo LangGraph de FacturaTess U4 (Tessy AI en código).

Arquitectura de nodos y control (coincide 1 a 1 con el diagrama Mermaid exportado):
  START -> validar_entrada -> agente <-> [aprobacion_humana ->] herramientas -> salida -> END

Memoria:
  - Corto plazo (checkpointer SqliteSaver): historial de la sesión por thread_id.
  - Largo plazo (store SqliteStore): preferencias estables por contribuyente entre sesiones.
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.store.base import BaseStore
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command, interrupt

from .config import CHAT_MODEL, DATOS, MAX_PASOS, crear_llm, langsmith_activo
from .gobernanza import (
    auditar,
    detenido,
    filtrar_salida,
    limpiar_resultado_externo,
    revisar_entrada_usuario,
    revisar_llamada_herramienta,
)
from .herramientas import (
    HERRAMIENTAS_BASE,
    crear_herramienta_memoria_larga,
    persistir_solicitud_cfdi,
    validar_registro_solicitud,
)


class Estado(TypedDict, total=False):
    """Estado mínimo compartido entre nodos del grafo."""

    messages: Annotated[list, add_messages]
    cliente_sesion: str | None
    origen: str
    pasos: int
    bloqueado: bool
    herramientas_usadas: list[str]
    aprobacion: dict[str, Any] | None


def _texto_de(msg) -> str:
    contenido = getattr(msg, "content", "")
    if isinstance(contenido, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in contenido).strip()
    return str(contenido).strip()


def _preferencias_usuario(store: BaseStore | None, cliente_id: str | None) -> str:
    if store is None or not cliente_id:
        return "Ninguna registrada todavía."
    try:
        items = store.search(("cliente", cliente_id.upper()), limit=20)
    except Exception:
        return "Ninguna registrada todavía."
    if not items:
        return "Ninguna registrada todavía."
    return "; ".join(f"{it.key}: {it.value.get('valor', '')}" for it in items)


def _prompt_sistema(cliente_sesion: str | None, preferencias: str) -> str:
    sesion = cliente_sesion or "Visitante o cliente por identificar"
    return (
        "Eres Tessy AI, copiloto fiscal y operativo de FacturaTess (México) para regímenes RESICO y PFAE.\n"
        f"Sesión actual: {sesion}.\n"
        f"Preferencias persistentes en memoria de largo plazo: {preferencias}\n\n"
        "Cómo debes actuar:\n"
        "1. Para consultar planes, reglas de RESICO, deducibles, gasolina o contacto, usa `consultar_info_fiscal`.\n"
        "2. Para verificar estatus de un folio FT-XXXX, llama SIEMPRE primero a `consultar_cliente_y_regimen`.\n"
        "3. Para calcular retenciones (ISR/IVA en RESICO) o validar deducibilidad (gasolina / efectivo), "
        "llama SIEMPRE a `calcular_retenciones_y_deducibilidad`; nunca calcules cifras mentalmente sin usar la herramienta.\n"
        "4. Para días festivos oficiales en México o cierre del día 17, usa `consultar_dias_festivos_mx`. "
        "Si el servicio falla o no responde, NO adivines fechas ni días de la semana: informa claramente que no está disponible.\n"
        "5. Para cotizaciones USD a MXN, usa `consultar_tipo_cambio_mxn`.\n"
        "6. Para dudas técnicas sobre CFDI 4.0 XML, validación SAT o librerías (`CfdiUtils` / `python-satcfdi`), usa `consultar_documentacion_mcp` (repositorio por defecto `/websites/cfdiutils_readthedocs_io_es`).\n"
        "7. Para guardar preferencias estables del usuario (uso de CFDI, moneda, correo de envío), usa `guardar_preferencia_cliente`.\n"
        "8. Para registrar una solicitud (Factura CFDI, Auditoria Gasto o Asesoria), PRIMERO verifica el folio con `consultar_cliente_y_regimen` y LUEGO usa `registrar_solicitud_cfdi`; "
        "toda creación pasa por aprobación humana antes de quedar guardada. Si faltan datos o la cuenta está suspendida, no inventes nada.\n"
        "9. Alcance y seguridad: NO timbras CFDI reales ante el SAT, NO muestras listas completas ni datos de otros clientes y respondes en español conciso."
    )


def _herramientas_activas(store: BaseStore | None, get_cliente=None) -> dict[str, Any]:
    mem_tool = crear_herramienta_memoria_larga(store, get_cliente)
    lista = [*HERRAMIENTAS_BASE, mem_tool]
    return {h.name: h for h in lista}


def construir_grafo(store: BaseStore | None = None, checkpointer=None, modelo: str | None = None):
    """Construye y compila el StateGraph de FacturaTess U4."""
    mapa_tools = _herramientas_activas(store, None)
    lista_tools = list(mapa_tools.values())

    def validar_entrada(estado: Estado) -> dict:
        """Nodo 1: aplica guardrail preventivo de entrada y reinicia contadores de turno."""
        mensajes = estado.get("messages") or []
        ultimo_humano = next((m for m in reversed(mensajes) if isinstance(m, HumanMessage)), None)
        texto = _texto_de(ultimo_humano) if ultimo_humano else ""
        origen = estado.get("origen", "cli")
        bloqueo_msg = revisar_entrada_usuario(texto, origen=origen)
        if bloqueo_msg:
            return {
                "messages": [AIMessage(content=bloqueo_msg)],
                "bloqueado": True,
                "pasos": 0,
                "aprobacion": None,
            }
        return {"bloqueado": False, "pasos": 0, "aprobacion": None}

    def agente(estado: Estado, *, store: BaseStore) -> dict:
        """Nodo 2: invoca Gemini con herramientas vinculadas, memoria larga y tolerancia a picos 503/429."""
        if detenido():
            return {"messages": [AIMessage(content="Asistente detenido por kill-switch.")]}
        cliente_id = estado.get("cliente_sesion")
        prefs = _preferencias_usuario(store, cliente_id)
        llm_base = crear_llm(modelo=modelo, con_respaldo=False).bind_tools(lista_tools)
        recorte = estado.get("messages", [])[-16:]
        entrada_msgs = [SystemMessage(content=_prompt_sistema(cliente_id, prefs))] + recorte

        ultimo_err: Exception | None = None
        modelos_a_probar = [None] if modelo else [None, "gemini-2.5-flash", "gemini-2.5-flash-lite"]
        for cand in modelos_a_probar:
            for intento in range(1, 3):
                try:
                    mod = llm_base if cand is None else crear_llm(modelo=cand, con_respaldo=False).bind_tools(lista_tools)
                    respuesta = mod.invoke(entrada_msgs)
                    return {"messages": [respuesta]}
                except Exception as e:
                    ultimo_err = e
                    msg_err = str(e)
                    if "503" in msg_err or "429" in msg_err or "UNAVAILABLE" in msg_err or "RESOURCE_EXHAUSTED" in msg_err:
                        time.sleep(2.5 * intento)
                        continue
                    raise
        return {
            "messages": [
                AIMessage(
                    content=(
                        f"El servicio del modelo está saturado temporalmente ({type(ultimo_err).__name__}). "
                        "Por favor intenta nuevamente en unos segundos."
                    )
                )
            ]
        }

    def aprobacion_humana(estado: Estado) -> dict:
        """Nodo 3: valida reglas de alto impacto y pausa el grafo con interrupt() para revisión humana."""
        ultimo = estado["messages"][-1]
        llamada_reg = next(
            (tc for tc in getattr(ultimo, "tool_calls", []) if tc["name"] == "registrar_solicitud_cfdi"),
            None,
        )
        if not llamada_reg:
            return {"aprobacion": None}

        args = llamada_reg.get("args") or {}
        origen = estado.get("origen", "cli")
        bloqueo_politica = revisar_llamada_herramienta(
            "registrar_solicitud_cfdi",
            args,
            estado.get("cliente_sesion"),
            origen=origen,
        )
        if bloqueo_politica:
            return {"aprobacion": {"aprobado": False, "motivo": bloqueo_politica, "validado": False}}

        ok, msg, payload = validar_registro_solicitud(
            args.get("codigo_cliente", ""),
            args.get("tipo_servicio", ""),
            args.get("monto_mxn", 0),
            args.get("descripcion", ""),
        )
        if not ok:
            return {"aprobacion": {"aprobado": False, "motivo": msg, "validado": False}}

        decision = interrupt(
            {
                "accion": "registrar_solicitud_cfdi",
                "datos": payload,
                "mensaje": (
                    f"Aprobación humana requerida: {payload['tipo_servicio']} para "
                    f"{payload['codigo_cliente']} ({payload['nombre_cliente']}) por "
                    f"${payload['monto_mxn']:,.2f} MXN [{payload['prioridad']}]."
                ),
            }
        )
        aprobado = bool((decision or {}).get("aprobado", False))
        nota = str((decision or {}).get("nota", "")).strip()
        auditar(
            origen,
            "aprobacion_humana",
            "hitl",
            "permitir" if aprobado else "denegar",
            f"{payload['codigo_cliente']} {payload['tipo_servicio']} ${payload['monto_mxn']} -> {aprobado}",
        )
        return {"aprobacion": {"aprobado": aprobado, "motivo": nota, "validado": True, "payload": payload}}

    def herramientas(estado: Estado) -> dict:
        """Nodo 4 (GuardedToolNode): valida permisos/identidad, ejecuta herramientas y limpia salidas."""
        ultimo = estado["messages"][-1]
        cliente_sesion = estado.get("cliente_sesion")
        origen = estado.get("origen", "cli")
        aprobacion = estado.get("aprobacion")
        nuevos_msgs: list[ToolMessage] = []
        usadas = list(estado.get("herramientas_usadas") or [])

        for tc in getattr(ultimo, "tool_calls", []):
            nombre = tc["name"]
            args = tc.get("args") or {}
            usadas.append(nombre)

            motivo_bloqueo = revisar_llamada_herramienta(nombre, args, cliente_sesion, origen=origen)
            if motivo_bloqueo:
                nuevos_msgs.append(ToolMessage(tool_call_id=tc["id"], name=nombre, content=motivo_bloqueo))
                continue

            if nombre == "registrar_solicitud_cfdi":
                if aprobacion and not aprobacion.get("validado", False):
                    res = aprobacion.get("motivo", "Solicitud rechazada por validación.")
                elif aprobacion and aprobacion.get("aprobado"):
                    payload = aprobacion["payload"]
                    folio_sol = persistir_solicitud_cfdi(payload)
                    res = (
                        f"Solicitud aprobada por supervisor y guardada ({folio_sol}) para "
                        f"{payload['codigo_cliente']} ({payload['nombre_cliente']}): "
                        f"{payload['tipo_servicio']} por ${payload['monto_mxn']:,.2f} MXN "
                        f"[Prioridad: {payload['prioridad']}]."
                    )
                else:
                    motivo = (aprobacion or {}).get("motivo") or "Rechazada por el supervisor humano."
                    res = f"Solicitud NO guardada en FT_Solicitudes_U4.csv: {motivo}"
                nuevos_msgs.append(ToolMessage(tool_call_id=tc["id"], name=nombre, content=res))
                continue

            tool_obj = mapa_tools.get(nombre)
            if tool_obj is None:
                nuevos_msgs.append(
                    ToolMessage(tool_call_id=tc["id"], name=nombre, content=f"Herramienta desconocida: {nombre}")
                )
                continue

            try:
                crudo = str(tool_obj.invoke(args))
            except Exception as e:
                crudo = f"Error controlado al ejecutar {nombre}: {type(e).__name__}: {e}"

            limpio, retirados = limpiar_resultado_externo(crudo)
            if retirados:
                auditar(origen, "bloqueo", "filtro_inyeccion", "denegar", f"Dato sospechoso en {nombre}: {retirados[0]}")
            nuevos_msgs.append(ToolMessage(tool_call_id=tc["id"], name=nombre, content=limpio))

        pasos = int(estado.get("pasos", 0)) + 1
        return {
            "messages": nuevos_msgs,
            "pasos": pasos,
            "herramientas_usadas": usadas,
            "aprobacion": None,
        }

    def salida(estado: Estado) -> dict:
        """Nodo 5: aplica máscara PII de salida si corresponde."""
        mensajes = estado.get("messages") or []
        if not mensajes:
            return {}
        ultimo = mensajes[-1]
        if isinstance(ultimo, AIMessage):
            original = _texto_de(ultimo)
            filtrado = filtrar_salida(original)
            if filtrado != original:
                auditar(estado.get("origen", "cli"), "enmascaramiento", "mascara_datos", "permitir", "Salida enmascarada")
                return {"messages": [AIMessage(id=ultimo.id, content=filtrado)]}
        return {}

    def enrutar_entrada(estado: Estado) -> str:
        return "bloqueado" if estado.get("bloqueado") else "continuar"

    def enrutar_agente(estado: Estado) -> str:
        if int(estado.get("pasos", 0)) >= MAX_PASOS or detenido():
            return "salida"
        ultimo = estado["messages"][-1]
        tool_calls = getattr(ultimo, "tool_calls", None) or []
        if not tool_calls:
            return "salida"
        if any(tc["name"] == "registrar_solicitud_cfdi" for tc in tool_calls):
            return "aprobacion"
        return "herramientas"

    def enrutar_herramientas(estado: Estado) -> str:
        if int(estado.get("pasos", 0)) >= MAX_PASOS or detenido():
            return "salida"
        return "agente"

    builder = StateGraph(Estado)
    builder.add_node("validar_entrada", validar_entrada)
    builder.add_node("agente", agente)
    builder.add_node("aprobacion_humana", aprobacion_humana)
    builder.add_node("herramientas", herramientas)
    builder.add_node("salida", salida)

    builder.add_edge(START, "validar_entrada")
    builder.add_conditional_edges(
        "validar_entrada",
        enrutar_entrada,
        {"bloqueado": "salida", "continuar": "agente"},
    )
    builder.add_conditional_edges(
        "agente",
        enrutar_agente,
        {"aprobacion": "aprobacion_humana", "herramientas": "herramientas", "salida": "salida"},
    )
    builder.add_edge("aprobacion_humana", "herramientas")
    builder.add_conditional_edges(
        "herramientas",
        enrutar_herramientas,
        {"agente": "agente", "salida": "salida"},
    )
    builder.add_edge("salida", END)

    return builder.compile(checkpointer=checkpointer, store=store)


class SesionAgente:
    """Administra conexiones SQLite de memoria corta/larga y el ciclo de invocación del grafo."""

    def __init__(self, modelo: str | None = None, persistente: bool = True):
        DATOS.mkdir(parents=True, exist_ok=True)
        if persistente:
            self.conn_corto = sqlite3.connect(DATOS / "memoria_corta.sqlite", check_same_thread=False)
            self.conn_largo = sqlite3.connect(
                DATOS / "memoria_larga.sqlite", check_same_thread=False, isolation_level=None
            )
        else:
            self.conn_corto = sqlite3.connect(":memory:", check_same_thread=False)
            self.conn_largo = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)

        self.checkpointer = SqliteSaver(self.conn_corto)
        self.store = SqliteStore(self.conn_largo)
        self.store.setup()
        self.grafo = construir_grafo(store=self.store, checkpointer=self.checkpointer, modelo=modelo)

    def cerrar(self) -> None:
        self.conn_corto.close()
        self.conn_largo.close()

    def exportar_mermaid(self) -> str:
        """Genera el diagrama Mermaid directamente desde el grafo compilado."""
        return self.grafo.get_graph().draw_mermaid()

    def _config(self, thread_id: str, tags: list[str] | None = None, metadata: dict | None = None) -> dict:
        cfg: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": 25,
        }
        if tags:
            cfg["tags"] = tags
        if metadata:
            cfg["metadata"] = metadata
        return cfg

    def interrupcion_pendiente(self, thread_id: str) -> dict | None:
        estado = self.grafo.get_state(self._config(thread_id))
        for tarea in getattr(estado, "tasks", []) or []:
            if getattr(tarea, "interrupts", None):
                return tarea.interrupts[0].value
        return None

    def enviar_mensaje(
        self,
        texto: str,
        thread_id: str = "sesion-default",
        cliente_sesion: str | None = None,
        origen: str = "cli",
        tags: list[str] | None = None,
        metadata: dict | None = None,
    ) -> dict[str, Any]:
        """Envía un mensaje al grafo y devuelve respuesta, herramientas usadas e interrupción (si aplica)."""
        cfg = self._config(
            thread_id,
            tags=tags or ["facturatess-u4", origen],
            metadata={
                "modelo": CHAT_MODEL,
                "cliente_sesion": cliente_sesion or "anonimo",
                "langsmith": langsmith_activo(),
                **(metadata or {}),
            },
        )
        antes_estado = self.grafo.get_state(cfg).values or {}
        herramientas_antes = len(antes_estado.get("herramientas_usadas") or [])

        res = self.grafo.invoke(
            {
                "messages": [HumanMessage(content=texto)],
                "cliente_sesion": cliente_sesion,
                "origen": origen,
            },
            cfg,
        )
        return self._formatear_resultado(thread_id, res, herramientas_antes)

    def responder_aprobacion(
        self,
        thread_id: str,
        aprobado: bool,
        nota: str = "",
        tags: list[str] | None = None,
        metadata: dict | None = None,
    ) -> dict[str, Any]:
        """Reanuda una pausa interrupt() con Command(resume=...)."""
        cfg = self._config(thread_id, tags=tags, metadata=metadata)
        antes_estado = self.grafo.get_state(cfg).values or {}
        herramientas_antes = len(antes_estado.get("herramientas_usadas") or [])
        res = self.grafo.invoke(Command(resume={"aprobado": aprobado, "nota": nota}), cfg)
        return self._formatear_resultado(thread_id, res, herramientas_antes)

    def _formatear_resultado(self, thread_id: str, res: dict, herramientas_antes: int) -> dict[str, Any]:
        interrupcion = self.interrupcion_pendiente(thread_id)
        mensajes = res.get("messages") or []
        respuesta = _texto_de(mensajes[-1]) if mensajes else ""
        todas_tools = res.get("herramientas_usadas") or []
        tools_turno = todas_tools[herramientas_antes:]
        return {
            "respuesta": respuesta,
            "herramientas_turno": tools_turno,
            "interrupcion": interrupcion,
            "bloqueado": bool(res.get("bloqueado")),
        }
