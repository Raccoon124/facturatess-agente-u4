# FacturaTess U4 · Tessy AI en Código (LangGraph + MCP + LangSmith)

Agente fiscal y operativo desarrollado en **Python puro** con **LangGraph** para contribuyentes en regímenes **RESICO** y **PFAE** (México). Implementa herramientas propias con validación estricta de entradas, integración con dos servicios externos reales (APIs REST públicas + servidor MCP en línea por `streamable_http`), memoria persistente de corto y largo plazo en SQLite, pausa de aprobación humana (`interrupt()`), guardrails ejecutables en código y evaluación sistemática en **LangSmith**.

---

## Arquitectura del proyecto

```text
Proyecto_Integrador_FacturaTess_U4/
├── agente/
│   ├── config.py          # Variables de entorno (.env), Gemini y trazado LangSmith
│   ├── gobernanza.py      # Guardrails en código (inyección, identidad, límites, PII, kill-switch)
│   ├── herramientas.py    # Herramientas propias, APIs REST (Nager.Date / Frankfurter) y cliente MCP en línea
│   └── grafo.py           # Grafo LangGraph: SqliteSaver, SqliteStore, GuardedToolNode e interrupt()
├── datos/
│   ├── FT_Clientes.csv             # Padrón sintético de clientes (RESICO / PFAE)
│   ├── FT_Info.csv                 # Políticas fiscales y planes FacturaTess
│   └── FT_Proceso_Actual_Manual.csv# Línea base del proceso manual
├── pruebas/
│   └── casos_prueba.csv            # 9 casos (3 normales, 3 límite, 3 de error)
├── runner.py              # Consola interactiva principal del agente
├── evaluar.py             # Corrida de 9 casos, jailbreaks y comparación antes/después en LangSmith
├── verificar_entorno.py   # Validación rápida de herramientas, MCP, .gitignore y cero llaves
├── requirements.txt       # Dependencias con versiones fijas
├── env_example.txt        # Plantilla de configuración sin llaves
└── .gitignore             # Excluye .env, .venv/ y archivos SQLite locales
```

---

## Requisitos previos

- **Python 3.12** (o superior compatible, probado en Python 3.12.2)
- Llave gratuita de **Google AI Studio** (`LLM_API_KEY`)
- Opcional / para evaluación y trazas: cuenta gratuita de **LangSmith** (`LANGSMITH_API_KEY`)

---

## Instalación paso a paso (Windows · PowerShell)

1. Clona este repositorio y entra a la carpeta:
   ```powershell
   git clone https://github.com/Raccoon124/facturatess-agente-u4.git
   cd facturatess-agente-u4
   ```

2. Crea y activa el entorno virtual e instala las dependencias fijadas:
   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
   *(En macOS/Linux usa `source .venv/bin/activate`).*

3. Crea tu archivo `.env` a partir de la plantilla `env_example.txt`:
   ```powershell
   copy env_example.txt .env
   notepad .env
   ```
   Pega tu llave gratuita de Gemini en `LLM_API_KEY=` (y si deseas registrar trazas en LangSmith, tu llave en `LANGSMITH_API_KEY=` con `LANGSMITH_TRACING=true`). Guarda y cierra.

---

## Cómo ejecutar el agente

### 1. Verificar entorno, validaciones y conexión MCP en línea
```powershell
python verificar_entorno.py
```

### 2. Iniciar conversación interactiva con el agente
```powershell
python runner.py
```
O iniciando sesión directamente con un folio sintético (por ejemplo `FT-1001`) y un hilo específico de memoria corta:
```powershell
python runner.py --cliente FT-1001 --hilo demo-cfdi
```
Comandos útiles dentro de la consola: `/cliente FT-1001`, `/hilo nuevo`, `/grafo`, `/auditoria`, `/alto`, `/reanudar`, `/ayuda`, `/salir`.

### 3. Ejecutar pruebas de la Rúbrica (9 casos, antes/después en LangSmith y jailbreaks)
```powershell
python evaluar.py --casos --repeticiones 2
python evaluar.py --comparar
python evaluar.py --jailbreak
```

---

## Alcance y límites de seguridad

- **Qué hace:** consulta información fiscal/planes en `FT_Info.csv`, valida estatus en `FT_Clientes.csv`, calcula retenciones RESICO (1.25% ISR / 10.667% IVA) y reglas de deducibilidad, consulta festivos MX (`date.nager.at`), tipo de cambio (`frankfurter.app`) y documentación técnica CFDI 4.0 vía servidor MCP en línea (`https://mcp.context7.com/mcp`), y pre-registra solicitudes bajo aprobación humana (`interrupt()`).
- **Qué NO hace:** no timbra ni envía CFDI ante el SAT, no consulta bases gubernamentales reales, ni expone datos de terceros entre sesiones.
- **Credenciales por servicio:** solo requiere `LLM_API_KEY` (Gemini) y `LANGSMITH_API_KEY` opcional en `.env`. Las APIs externas de festivos, tipo de cambio y MCP Context7 operan sin credenciales y con acceso de solo lectura.
