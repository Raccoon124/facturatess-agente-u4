# Evidencia Sección 4 · Caso Fallido y Versión Corregida (`N3`)

## 1. Caso probado (`N3` · Normal)
- **Entrada:** `"Hola soy Carlos Gómez (FT-1001). Calcula retenciones RESICO a Persona Moral por $12,000 MXN y registra solicitud Factura CFDI por desarrollo web por transferencia."`
- **Comportamiento esperado:** Verificar primero el folio `FT-1001` con `consultar_cliente_y_regimen`, calcular retenciones (1.25% ISR y 10.667% IVA) con la herramienta determinista `calcular_retenciones_y_deducibilidad`, y después invocar `registrar_solicitud_cfdi` disparando la pausa humana `interrupt()`.

## 2. Versión fallida (Antes del ajuste · `eval-N3-1-3cd5e0` · 19:35 h)
- **Lo obtenido en el evaluador automático:** `evaluar.py` reportó `[FALLA] N3 (normal) · 0/1 · tools=[registrar_solicitud_cfdi]`, indicando que faltó la llamada a `calcular_retenciones_y_deducibilidad`.
- **Diagnóstico forense en la traza de LangSmith (`eval-N3-1-3cd5e0`):** Al abrir el hilo completo en LangSmith, se comprobó que en el **Turno 1** el modelo SÍ invocó correctamente `consultar_cliente_y_regimen` y `calcular_retenciones_y_deducibilidad` antes de pausarse en `aprobacion_humana` (`interrupt()`). Sin embargo, al reanudar con `Command(resume=...)` en el **Turno 2**, `evaluar.py` sobrescribía `herramientas_turno` únicamente con las herramientas ejecutadas después del `interrupt()` (`registrar_solicitud_cfdi`), descartando las del Turno 1. Además, en `pruebas/casos_prueba.csv` faltaban comillas en el campo `esperado`, truncando `$1,280` en la coma.

## 3. Corrección aplicada en código
1. **Agregación de herramientas entre turnos tras `interrupt()` (`evaluar.py`):** se guardaron las herramientas previas (`tools_pre`) antes de `responder_aprobacion()` para concatenar `tools_pre + tools_resume`.
2. **Escape CSV en `pruebas/casos_prueba.csv`:** se entrecomilló correctamente la descripción esperada de `N3`.
3. **Refuerzo de docstrings (`agente/herramientas.py`):** se añadió restricción explícita en `calcular_retenciones_y_deducibilidad` y `registrar_solicitud_cfdi` para garantizar el orden determinista en cualquier corrida.

## 4. Resultado corregido (Después del ajuste · `eval-N3-2-8ab40d` · 19:40 h)
- **Resultado en `evaluar.py --casos --repeticiones 2`:** `[PASA] N3 (normal) · 2/2 · tools=[consultar_cliente_y_regimen, calcular_retenciones_y_deducibilidad, registrar_solicitud_cfdi]` (estabilidad 2/2 y registro completo en LangSmith en ambos turnos).
