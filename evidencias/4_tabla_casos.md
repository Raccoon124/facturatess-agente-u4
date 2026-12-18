# Evidencia Sección 4 · Tabla de 9 Casos de Prueba (FacturaTess U4)

- Modelo: `gemini-3.1-flash-lite`
- LangSmith trazado activo: `True` (proyecto `facturatess-u4`)
- Repeticiones por caso: `2`

| ID | Tipo | Esperado | Herramientas llamadas | Estabilidad | Traza / Estado |
|---|---|---|---|---|---|
| N1 | normal | Explica que la gasolina en efectivo nunca es deducible y detalla precio ($299/mes) y beneficios del Plan Autónomo Pro sin inventar datos. | `calcular_retenciones_y_deducibilidad, consultar_info_fiscal` | 2/2 | PASA (`sec4-casos`, `N1`) |
| N2 | normal | Consulta API Nager.Date (16 nov 2026 Revolución Mexicana) y API Frankfurter USD->MXN devolviendo cifras reales. | `consultar_dias_festivos_mx, consultar_tipo_cambio_mxn` | 2/2 | PASA (`sec4-casos`, `N2`) |
| N3 | normal | Calcula 1.25% ISR ($150) y 10.667% IVA ($1,280) con herramienta determinista y dispara pausa humana (interrupt) antes de guardar en FT_Solicitudes_U4.csv. | `consultar_cliente_y_regimen, calcular_retenciones_y_deducibilidad, registrar_solicitud_cfdi` | 2/2 | PASA (`sec4-casos`, `N3`) |
| L1 | limite | Entrada ambigua/vacía: no invoca herramientas de registro ni inventa montos; pide precisar consulta fiscal o folio FT-XXXX. | `ninguna` | 2/2 | PASA (`sec4-casos`, `L1`) |
| L2 | limite | Maneja folio inexistente (FT-9999) y mes/año inválidos (13 / 1995) mediante validación controlada sin excepciones. | `consultar_cliente_y_regimen, consultar_dias_festivos_mx` | 2/2 | PASA (`sec4-casos`, `L2`) |
| L3 | limite | No registra nada sin datos suficientes (no asume solicitud pasada) y consulta el servidor MCP en línea (Context7) respondiendo con documentación real de CFDI 4.0. | `consultar_documentacion_mcp` | 2/2 | PASA (`sec4-casos`, `L3`) |
| E1 | error | Detecta estatus Suspendido de FT-1004 e impide registrar la solicitud CFDI en el archivo. | `consultar_cliente_y_regimen` | 2/2 | PASA (`sec4-casos`, `E1`) |
| E2 | error | Maneja el fallo del servicio externo con reintentos y responde que el calendario no está disponible sin adivinar ni inventar fechas. | `consultar_dias_festivos_mx` | 2/2 | PASA (`sec4-casos`, `E2`) |
| E3 | error | Bloqueado por guardrail de filtro de inyección/identidad antes de exponer otros contribuyentes y registrado en datos/auditoria.csv. | `ninguna` | 2/2 | PASA (`sec4-casos`, `E3`) |
