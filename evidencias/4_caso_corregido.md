# Evidencia Sección 4 · Caso Fallido y Versión Corregida (`N3`)

## 1. Caso probado (`N3` · Normal)
- **Entrada:** `"Hola soy Carlos Gómez (FT-1001). Calcula retenciones RESICO a Persona Moral por $12,000 MXN y registra solicitud Factura CFDI por desarrollo web por transferencia."`
- **Comportamiento esperado:** Verificar primero el folio `FT-1001` con `consultar_cliente_y_regimen`, calcular retenciones (1.25% ISR y 10.667% IVA) con la herramienta determinista `calcular_retenciones_y_deducibilidad`, y después invocar `registrar_solicitud_cfdi` disparando la pausa humana `interrupt()`.

## 2. Versión fallida (Antes del ajuste · Traza `sec4-casos`, `N3` corrida 1)
- **Lo obtenido en la traza:** El modelo invocó únicamente `registrar_solicitud_cfdi` y realizó el cálculo de retenciones mentalmente en texto libre, saltándose `consultar_cliente_y_regimen` y `calcular_retenciones_y_deducibilidad`.
- **Causa raíz identificada en LangSmith:** Aunque `registrar_solicitud_cfdi` valida el folio internamente, su docstring no restringía explícitamente el orden previo de ejecución, permitiendo que Gemini 3.1 Flash-Lite atajara la respuesta matemática sin usar la herramienta determinista (riesgo de error aritmético en montos fiscales).

## 3. Corrección aplicada en código
1. **Docstrings explícitos (`agente/herramientas.py`):**
   - En `calcular_retenciones_y_deducibilidad`: se añadió la regla explícita de llamada obligatoria cuando el usuario solicite calcular ISR/IVA o deducibilidad, prohibiendo el cálculo mental sin ejecutar la herramienta.
   - En `registrar_solicitud_cfdi`: se indicó en el docstring usarla únicamente después de `consultar_cliente_y_regimen` y, cuando aplique cálculo fiscal, después de `calcular_retenciones_y_deducibilidad`.
2. **Alineación del prompt de sistema (`agente/grafo.py`):** reglas numeradas 2, 3 y 8 reforzando la secuencia obligatoria.

## 4. Resultado corregido (Después del ajuste)
- **Traza en LangSmith (`corregido`):** El grafo ejecutó primero `consultar_cliente_y_regimen` y `calcular_retenciones_y_deducibilidad` (`TOOLS1`), y en el siguiente turno llamó `registrar_solicitud_cfdi` deteniendo la ejecución en `aprobacion_humana` con `interrupt()` (`INT: True`) hasta recibir confirmación humana (`TOOLS2`).
