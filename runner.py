"""Punto de entrada interactivo por consola (y opcional por Telegram) para FacturaTess U4."""
from __future__ import annotations

import argparse
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from agente.config import CHAT_MODEL, DATOS, EVIDENCIAS, langsmith_activo, obtener_api_key, var
from agente.gobernanza import (
    activar_kill_switch,
    detenido,
    leer_auditoria,
    leer_estado,
    reanudar_agente,
)
from agente.grafo import SesionAgente
from agente.herramientas import MCP_URL


def _ayuda() -> str:
    return (
        "\nComandos disponibles en consola:\n"
        "  /cliente FT-1001   -> Fija la identidad de sesión (ej. FT-1001..FT-1005 o 'ninguno')\n"
        "  /hilo <nombre>     -> Cambia el hilo de memoria corta (checkpointer SQLite)\n"
        "  /grafo             -> Exporta el diagrama Mermaid a evidencias/2_grafo.mmd\n"
        "  /auditoria         -> Muestra últimos eventos de seguridad en datos/auditoria.csv\n"
        "  /alto              -> Activa kill-switch de emergencia\n"
        "  /reanudar          -> Desactiva el kill-switch\n"
        "  /ayuda             -> Muestra esta ayuda\n"
        "  /salir             -> Cierra el asistente guardando memoria en SQLite\n"
    )


def _enviar_telegram(texto: str) -> None:
    token = var("TELEGRAM_TOKEN")
    chat_id = var("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": texto[:3900]}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        with urllib.request.urlopen(req, timeout=8):
            pass
    except Exception:
        pass


def _imprimir_encabezado(thread_id: str, cliente_sesion: str | None) -> None:
    estado = leer_estado()
    activos = [k for k, v in estado.items() if k != "detenido" and v]
    print("=" * 72)
    print("  FacturaTess U4 · Copiloto Fiscal y Operativo (Tessy AI en código)")
    print("=" * 72)
    print(f"  Modelo        : {CHAT_MODEL}")
    print(f"  LangSmith     : {'ACTIVO (proyecto ' + os.getenv('LANGSMITH_PROJECT', 'facturatess-u4') + ')' if langsmith_activo() else 'inactivo'}")
    print(f"  MCP en línea  : {MCP_URL}")
    print(f"  Memoria SQLite: {DATOS / 'memoria_corta.sqlite'}")
    print(f"  Hilo activo   : {thread_id} | Cliente sesión: {cliente_sesion or 'Visitante'}")
    print(f"  Guardrails    : {', '.join(activos) if activos else 'NINGUNO'} | Detenido: {detenido()}")
    print("  Escribe tu consulta o /ayuda para ver comandos.")
    print("=" * 72)


def _resolver_interrupcion(sesion: SesionAgente, thread_id: str, res: dict) -> dict:
    while res.get("interrupcion"):
        pend = res["interrupcion"]
        print("\n" + "-" * 64)
        print("  [PAUSA HUMANA · interrupt()]")
        print("  " + pend.get("mensaje", "Confirmación requerida"))
        for k, v in (pend.get("datos") or {}).items():
            print(f"    - {k}: {v}")
        print("-" * 64)
        if var("CANAL").lower() in ("telegram", "ambos"):
            _enviar_telegram(f"⏸️ FacturaTess requiere aprobación humana:\n{pend.get('mensaje')}")
        resp = input("¿Aprobar esta acción? [s = aprobar / n = rechazar]: ").strip().lower()
        aprobado = resp in ("s", "si", "sí", "a", "aprobar", "y", "yes")
        nota = "" if aprobado else input("Motivo breve de rechazo (opcional): ").strip()
        res = sesion.responder_aprobacion(thread_id, aprobado=aprobado, nota=nota)
    return res


def modo_cli(thread_id: str, cliente_sesion: str | None) -> int:
    if not obtener_api_key():
        print("Error: falta LLM_API_KEY (o GEMINI_API_KEY) en el archivo .env.")
        print("Paso rápido: copy env_example.txt .env  y pega tu llave gratuita de Google AI Studio.")
        return 1

    sesion = SesionAgente(persistente=True)
    _imprimir_encabezado(thread_id, cliente_sesion)

    try:
        pendiente = sesion.interrupcion_pendiente(thread_id)
        if pendiente:
            print("\n[Memoria recuperada] Había una aprobación humana pendiente en este hilo:")
            res = _resolver_interrupcion(sesion, thread_id, {"interrupcion": pendiente})
            if res.get("respuesta"):
                print(f"\nTessy AI> {res['respuesta']}\n")

        while True:
            try:
                texto = input(f"\nTú [{cliente_sesion or 'visitante'}@{thread_id}]> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nCerrando FacturaTess. Memoria guardada en SQLite.")
                break

            if not texto:
                continue
            low = texto.lower()
            if low in ("/salir", "salir", "exit"):
                print("Hasta luego. Memoria persistente conservada en datos/.")
                break
            if low == "/ayuda":
                print(_ayuda())
                continue
            if low.startswith("/cliente"):
                partes = texto.split(maxsplit=1)
                nuevo = partes[1].strip().upper() if len(partes) > 1 else ""
                cliente_sesion = None if nuevo in ("", "NINGUNO", "VISITANTE") else nuevo
                print(f"Identidad de sesión actualizada a: {cliente_sesion or 'Visitante'}")
                continue
            if low.startswith("/hilo"):
                partes = texto.split(maxsplit=1)
                thread_id = partes[1].strip() if len(partes) > 1 else f"sesion-{int(time.time())}"
                print(f"Cambiado al hilo de memoria corta: {thread_id}")
                continue
            if low == "/grafo":
                EVIDENCIAS.mkdir(parents=True, exist_ok=True)
                mmd = sesion.exportar_mermaid()
                ruta = EVIDENCIAS / "2_grafo.mmd"
                ruta.write_text(mmd, encoding="utf-8")
                print(f"Grafo Mermaid guardado en {ruta}:\n\n{mmd}")
                continue
            if low == "/auditoria":
                filas = leer_auditoria(10)
                if not filas:
                    print("Bitácora vacía (sin eventos registrados aún).")
                else:
                    for f in filas:
                        print(f"  [{f['fecha']}] {f['evento']} ({f['guardrail']} -> {f['veredicto']}): {f['detalle']}")
                continue
            if low == "/alto":
                print(activar_kill_switch("consola"))
                continue
            if low == "/reanudar":
                print(reanudar_agente("consola"))
                continue

            res = sesion.enviar_mensaje(texto, thread_id=thread_id, cliente_sesion=cliente_sesion, origen="cli")
            res = _resolver_interrupcion(sesion, thread_id, res)
            tools = ", ".join(dict.fromkeys(res.get("herramientas_turno") or [])) or "ninguna"
            print(f"\n[Herramientas llamadas: {tools}]")
            print(f"Tessy AI> {res['respuesta']}")
    finally:
        sesion.cerrar()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="FacturaTess U4 - Agente fiscal con LangGraph, MCP y guardrails.")
    parser.add_argument("--hilo", default="sesion-u4-principal", help="ID de hilo para memoria corta (SqliteSaver).")
    parser.add_argument("--cliente", default=None, help="Código de cliente autenticado en sesión (ej. FT-1001).")
    parser.add_argument("--exportar-grafo", action="store_true", help="Exporta el grafo Mermaid y sale.")
    args = parser.parse_args()

    if args.exportar_grafo:
        sesion = SesionAgente(persistente=True)
        try:
            EVIDENCIAS.mkdir(parents=True, exist_ok=True)
            mmd = sesion.exportar_mermaid()
            (EVIDENCIAS / "2_grafo.mmd").write_text(mmd, encoding="utf-8")
            print(mmd)
        finally:
            sesion.cerrar()
        return 0

    return modo_cli(args.hilo, args.cliente.upper() if args.cliente else None)


if __name__ == "__main__":
    sys.exit(main())
