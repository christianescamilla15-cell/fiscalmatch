# Reglas de negocio → pruebas

Ésta es la compuerta real de calidad (más que el % de cobertura): cada regla del dominio tiene al menos una
prueba que falla si la regla se rompe. Las referencias usan `archivo::prueba` desde la raíz del repo;
`backend/tests/test_reglas_doc.py` verifica que cada prueba citada exista y que ninguna regla se quede sin
prueba (corre en el CI).

Las pruebas que pasan por la API usan la base de datos real: **PostgreSQL 16** en el CI (obligatorio,
`FM_EXIGIR_POSTGRES=1`) y SQLite temporal en local. Para agregar una regla: escribe la prueba primero,
agrégala a la tabla y corre `pytest`.

## 1. Validación fiscal del CFDI 4.0 · `backend/app/services/validacion.py`

Trece reglas, evaluadas todas (no se corta al primer fallo); el CFDI pasa sólo si pasan todas. Las fuentes del
estándar son los esquemas públicos del SAT: `cfdv40.xsd` (http://www.sat.gob.mx/sitio_internet/cfd/4/cfdv40.xsd),
`implocal.xsd` (impuestos locales) y `catCFDI.xsd` (catálogos); cada variante de prueba cita la definición de la
que sale.

| # | Regla | Pruebas |
|---|---|---|
| V1 | Se evalúan las 13 reglas y se reportan todas, con su detalle | `backend/tests/test_validacion.py::test_se_evaluan_las_trece_reglas_sin_cortar_al_primer_fallo`, `backend/tests/test_validacion.py::test_cfdi_valido_pasa_todas_las_reglas` |
| V2 | ESTRUCTURA_CFDI40: `Version="4.0"` | `backend/tests/test_validacion.py::test_estructura_cfdi40_falla_con_version_anterior` |
| V3 | UUID_PRESENTE: timbre con UUID 8-4-4-4-12 hexadecimal | `backend/tests/test_validacion.py::test_uuid_presente_falla_sin_timbre`, `backend/tests/test_validacion.py::test_uuid_presente_falla_con_formato_incorrecto` |
| V4 | UUID_NO_DUPLICADO, sin distinguir mayúsculas | `backend/tests/test_validacion.py::test_uuid_no_duplicado_falla_si_ya_fue_cargado`, `backend/tests/test_validacion.py::test_uuid_duplicado_se_detecta_sin_importar_mayusculas` |
| V5 | RFC_EMISOR_VALIDO: persona moral (3 letras) o física (4) + AAMMDD + homoclave | `backend/tests/test_validacion.py::test_rfc_emisor_valido_falla_con_rfc_malformado` |
| V6 | RFC_RECEPTOR_ESPERADO: emitido a la empresa receptora configurada | `backend/tests/test_validacion.py::test_rfc_receptor_esperado_falla_si_la_factura_es_para_otro` |
| V7 | EMISOR_REGISTRADO: el emisor es una agencia activa del padrón | `backend/tests/test_validacion.py::test_emisor_registrado_falla_con_agencia_fuera_del_padron` |
| V8 | TOTALES_COHERENTES: SubTotal − Descuento + trasladados − retenidos + trasladados locales − retenidos locales = Total, al centavo (definición de Total en `cfdv40.xsd`; antes sólo sumaba SubTotal + trasladados y rechazaba comprobantes bien hechos con retenciones, descuento o impuestos locales) | `backend/tests/test_validacion.py::test_totales_coherentes_falla_cuando_no_suma`, `backend/tests/test_bordes_importes.py::test_cada_importe_del_xml_se_redondea_por_separado`, `backend/tests/test_variantes_cfdi40.py::test_variante_bien_formada_del_cfdi40_pasa_todas_las_reglas`, `backend/tests/test_variantes_cfdi40.py::test_variante_defectuosa_del_cfdi40_falla_solo_su_regla`, `backend/tests/test_variantes_cfdi40.py::test_un_cfdi_con_retenciones_y_descuento_se_carga_y_concilia` |
| V9 | MONEDA_MXN: las comisiones se liquidan sólo en pesos | `backend/tests/test_validacion.py::test_moneda_mxn_falla_con_divisa_extranjera` |
| V10 | IMPORTE_POSITIVO: Total > 0 | `backend/tests/test_validacion.py::test_importe_positivo_falla_con_total_en_cero`, `backend/tests/test_validacion.py::test_importe_positivo_falla_con_total_negativo` |
| V11 | SELLO_PRESENTE: Sello y Certificado no vacíos | `backend/tests/test_validacion.py::test_sello_presente_falla_sin_sello`, `backend/tests/test_validacion.py::test_sello_presente_falla_con_certificado_vacio` |
| V12 | CERTIFICADO_VIGENTE: SIMULACIÓN, sólo la forma (20 dígitos) y lo dice en el detalle | `backend/tests/test_validacion.py::test_certificado_vigente_falla_si_no_trae_20_digitos`, `backend/tests/test_validacion.py::test_certificado_vigente_declara_que_es_una_simulacion` |
| V13 | Una lista vacía de resultados NO aprueba (no se falla abierto) | `backend/tests/test_validacion.py::test_aprobado_exige_que_todas_pasen`, `backend/tests/test_validacion.py::test_aprobado_no_falla_abierto_con_lista_vacia` |
| V14 | El parseo es fiel: extrae sin corregir; Serie/Folio ausentes son NULL e impuestos ausentes valen 0 | `backend/tests/test_validacion.py::test_parseo_extrae_los_campos_del_comprobante`, `backend/tests/test_validacion.py::test_serie_y_folio_ausentes_quedan_en_none`, `backend/tests/test_validacion.py::test_impuestos_ausentes_valen_cero` |
| V16 | TIPO_INGRESO: la comisión se factura con `TipoDeComprobante="I"`; E, T, N y P se rechazan (`catCFDI.xsd`; antes una nota de crédito se validaba y conciliaba como factura) | `backend/tests/test_variantes_cfdi40.py::test_variante_defectuosa_del_cfdi40_falla_solo_su_regla`, `backend/tests/test_variantes_cfdi40.py::test_un_complemento_de_pago_no_es_una_factura_de_comision` |
| V17 | CONCEPTOS_CUADRAN: la suma de los importes de los conceptos (en `Decimal`, con sus seis decimales, redondeada una vez al centavo) = SubTotal, y la suma de sus descuentos = Descuento (`cfdv40.xsd`; antes no se revisaba) | `backend/tests/test_variantes_cfdi40.py::test_variante_defectuosa_del_cfdi40_falla_solo_su_regla`, `backend/tests/test_variantes_cfdi40.py::test_variante_bien_formada_del_cfdi40_pasa_todas_las_reglas` |
| V18 | El parseo extrae tipo, Descuento, TotalImpuestosRetenidos, impuestos locales (`TotaldeTraslados`/`TotaldeRetenciones`) y la suma de conceptos tal como vienen | `backend/tests/test_variantes_cfdi40.py::test_el_parseo_extrae_descuento_retenciones_impuestos_locales_y_conceptos` |
| V15 | El parseo sólo falla con un documento ilegible: XML mal formado o vacío, raíz distinta, sin Emisor, importe o fecha ilegible | `backend/tests/test_validacion.py::test_parseo_falla_con_xml_mal_formado`, `backend/tests/test_validacion.py::test_parseo_falla_con_xml_vacio`, `backend/tests/test_validacion.py::test_parseo_falla_si_la_raiz_no_es_comprobante`, `backend/tests/test_validacion.py::test_parseo_falla_sin_nodo_emisor`, `backend/tests/test_validacion.py::test_parseo_falla_con_importe_no_numerico`, `backend/tests/test_validacion.py::test_parseo_falla_con_fecha_invalida` |

## 2. Carga y archivo · `backend/app/api/routers_cfdi.py`

| # | Regla | Pruebas |
|---|---|---|
| A1 | Sólo archivos `.xml` no vacíos e interpretables como CFDI; si no, 400 y no se archiva nada | `backend/tests/test_carga_y_consulta.py::test_carga_de_un_archivo_inservible_responde_400_y_no_archiva` |
| A2 | Un CFDI rechazado SÍ se archiva (RECHAZADO) con sus 11 reglas y su evento de bitácora; responde 422 con las reglas fallidas | `backend/tests/test_carga_y_consulta.py::test_un_cfdi_rechazado_se_archiva_con_su_desglose_y_su_bitacora` |
| A3 | Sólo un CFDI validado se concilia; el rechazado no tiene conciliación | `backend/tests/test_carga_y_consulta.py::test_un_cfdi_rechazado_se_archiva_con_su_desglose_y_su_bitacora`, `backend/tests/test_paridad_golden.py::test_paridad_del_lote_contra_el_golden` |
| A4 | El XML original se guarda y se devuelve byte por byte, como adjunto `application/xml` | `backend/tests/test_carga_y_consulta.py::test_el_xml_original_se_devuelve_byte_por_byte` |
| A5 | Se acepta XML en UTF-8 (con o sin BOM) y en Latin-1 | `backend/tests/test_carga_y_consulta.py::test_un_xml_en_latin1_se_acepta` |

## 3. Conciliación · `backend/app/services/conciliacion.py`

| # | Regla | Pruebas |
|---|---|---|
| C1 | Sólo son candidatos los reportes del MISMO periodo y RFC de la agencia | `backend/tests/test_conciliacion.py::test_periodo_distinto_no_matchea`, `backend/tests/test_conciliacion.py::test_rfc_distinto_no_matchea` |
| C2 | Sin reporte del periodo → NO_MATCH (diferencia 0, sin reporte) | `backend/tests/test_conciliacion.py::test_sin_candidatos_es_no_match` |
| C3 | \|total − comisión\| ≤ umbral → MATCH; exacto o dentro de tolerancia | `backend/tests/test_conciliacion.py::test_match_exacto`, `backend/tests/test_conciliacion.py::test_dentro_de_tolerancia_absoluta`, `backend/tests/test_conciliacion.py::test_dentro_de_tolerancia_porcentual_importe_grande` |
| C4 | \|diferencia\| > umbral → PARCIAL | `backend/tests/test_conciliacion.py::test_fuera_de_tolerancia_es_parcial` |
| C5 | Umbral = max(tolerancia absoluta, comisión × porcentaje), ambos bordes inclusivos | `backend/tests/test_bordes_importes.py::test_tolerancia_absoluta_es_inclusiva`, `backend/tests/test_bordes_importes.py::test_tolerancia_porcentual_es_inclusiva` |
| C6 | La diferencia conserva el signo (+ factura de más, − de menos) | `backend/tests/test_conciliacion.py::test_diferencia_negativa_conserva_el_signo` |
| C7 | Con varios candidatos (no debería pasar: hay UNIQUE) se toma el más cercano y se avisa en el motivo | `backend/tests/test_conciliacion.py::test_varios_candidatos_toma_el_mas_cercano` |
| C8 | Los importes del motivo se escriben como pesos con separador de miles y signo al frente | `backend/tests/test_conciliacion.py::test_pesos_formatea_con_separador_de_miles_y_signo` |
| C9 | Un reporte de venta concilia a lo más UN comprobante en automático: el segundo que cuadraría con él va a excepción (PARCIAL, regla REPORTE_YA_CONCILIADO, con el UUID del primero en el motivo); entre varios reportes se prefiere el libre. Antes dos facturas del mismo importe con distinto UUID quedaban ambas conciliadas (pago doble) | `backend/tests/test_conciliacion.py::test_un_reporte_que_ya_concilia_otro_cfdi_manda_el_segundo_a_excepcion`, `backend/tests/test_conciliacion.py::test_entre_varios_reportes_se_prefiere_el_libre`, `backend/tests/test_invariantes.py::test_dos_cfdis_del_mismo_importe_no_se_concilian_contra_el_mismo_reporte` |
| C10 | Cada veredicto guarda la regla que lo decidió (EXACTA, EN_TOLERANCIA, FUERA_DE_TOLERANCIA, SIN_REPORTE, REPORTE_YA_CONCILIADO); se guarda como texto, no como ENUM nativo | `backend/tests/test_conciliacion.py::test_cada_veredicto_declara_la_regla_que_lo_decidio`, `backend/tests/test_invariantes.py::test_el_cfdi_que_ya_concilia_su_reporte_lo_conserva_al_reconciliar` |

## 4. Importes y redondeo

Criterio documentado (ADR 0002): todo importe es un **entero de centavos**. Del XML se lee con `Decimal` y
**ROUND_HALF_UP, cada atributo por separado**; el umbral porcentual se calcula en `Decimal` (el porcentaje
por su representación decimal, «0.005») y se **trunca** a centavos (ROUND_DOWN): nunca es más generoso que el
porcentaje exacto. En la base son BIGINT.

| # | Regla | Pruebas |
|---|---|---|
| I1 | Importe decimal → centavos exactos con `Decimal`, nunca `float` | `backend/tests/test_validacion.py::test_importes_decimales_se_convierten_a_centavos_exactos`, `backend/tests/test_validacion.py::test_conversion_a_centavos_no_pasa_por_float`, `backend/tests/test_validacion.py::test_cfdi_con_decimales_conserva_los_centavos` |
| I2 | Medio centavo redondea hacia arriba (ROUND_HALF_UP), atributo por atributo | `backend/tests/test_validacion.py::test_conversion_a_centavos_redondea_medio_hacia_arriba`, `backend/tests/test_bordes_importes.py::test_cada_importe_del_xml_se_redondea_por_separado` |
| I3 | El umbral porcentual se calcula en `Decimal` (21000 × 0.9 % = 189, no 188) | `backend/tests/test_bordes_importes.py::test_umbral_porcentual_se_calcula_en_decimal_y_no_en_float`, `backend/tests/test_bordes_importes.py::test_porcentaje_como_decimal_o_float_da_el_mismo_umbral` |
| I4 | El umbral porcentual se trunca a centavos (2,899.5 → 2,899) | `backend/tests/test_bordes_importes.py::test_umbral_porcentual_se_trunca_a_centavos` |
| I5 | Un CFDI mayor a INT32 ($21,474,836.47) se guarda, concilia y suma en el tablero | `backend/tests/test_bordes_importes.py::test_cfdi_mayor_a_int32_se_guarda_y_concilia` |

## 5. Periodo quincenal y fechas

Criterio (ADR 0004): la Fecha sin zona es hora local de expedición (Anexo 20) y se toma tal cual; con zona, se
lleva a `America/Mexico_City` (sin horario de verano desde oct-2022) antes de tomar el día. Días 1–15 → P1.

| # | Regla | Pruebas |
|---|---|---|
| F1 | Periodo = AAAA-MM-P1 (días 1–15) o P2 (16 al fin de mes), derivado de la fecha, nunca capturado | `backend/tests/test_bordes_fechas.py::test_periodo_quincenal` |
| F2 | Último segundo del 15 es P1 y primer segundo del 16 es P2; fin de mes, de año y bisiesto | `backend/tests/test_bordes_fechas.py::test_fecha_de_emision_y_quincena_en_hora_de_mexico` |
| F3 | Una Fecha con zona se convierte a hora de México antes de cortar la quincena (puede cambiar de mes o año) | `backend/tests/test_bordes_fechas.py::test_fecha_de_emision_y_quincena_en_hora_de_mexico`, `backend/tests/test_bordes_fechas.py::test_cfdi_con_fecha_utc_concilia_contra_la_quincena_de_mexico` |

## 6. Estados del CFDI (máquina de estados) · `ORIGENES_PERMITIDOS`

```
carga ──▶ VALIDADO ──conciliar──▶ CONCILIADO (MATCH) | EN_EXCEPCION (PARCIAL, NO_MATCH)
     └──▶ RECHAZADO (terminal)
EN_EXCEPCION ──resolver(aceptar)──▶ CONCILIADO · ──resolver(no aceptar)──▶ EN_EXCEPCION
VALIDADO / CONCILIADO / EN_EXCEPCION ──conciliar──▶ re-conciliación del motor
```

| # | Regla | Pruebas |
|---|---|---|
| E1 | Cada operación declara de qué estados parte; lo no declarado es transición inválida | `backend/tests/test_maquina_estados.py::test_cada_operacion_declara_estados_de_origen_existentes`, `backend/tests/test_maquina_estados.py::test_transiciones_por_operacion` |
| E2 | VALIDADO → CONCILIADO si MATCH; → EN_EXCEPCION si PARCIAL o NO_MATCH | `backend/tests/test_maquina_estados.py::test_validado_se_dictamina_segun_el_veredicto` |
| E3 | INVÁLIDA: conciliar un CFDI RECHAZADO o RECIBIDO (no cambia nada) | `backend/tests/test_maquina_estados.py::test_conciliar_sin_validacion_aprobada_es_transicion_invalida` |
| E4 | EN_EXCEPCION → CONCILIADO al aceptar (MATCH, MANUAL, con responsable y bitácora) | `backend/tests/test_maquina_estados.py::test_resolver_aceptando_cierra_la_excepcion` |
| E5 | EN_EXCEPCION → EN_EXCEPCION al no aceptar: se respeta el veredicto del motor y sigue en la cola | `backend/tests/test_maquina_estados.py::test_resolver_sin_aceptar_deja_el_cfdi_en_la_cola` |
| E6 | INVÁLIDA: resolver un CFDI CONCILIADO (servicio: TransicionInvalida; API: 409 sin cambios ni bitácora) | `backend/tests/test_maquina_estados.py::test_resolver_un_cfdi_conciliado_es_transicion_invalida`, `backend/tests/test_maquina_estados.py::test_resolver_un_cfdi_conciliado_responde_409_sin_cambios_ni_auditoria` |
| E7 | INVÁLIDA: reabrir una excepción ya aceptada (409) | `backend/tests/test_maquina_estados.py::test_una_excepcion_ya_aceptada_no_se_reabre` |
| E8 | Re-conciliar reemplaza el veredicto (no duplica) y limpia la resolución manual | `backend/tests/test_maquina_estados.py::test_reconciliar_cuando_llega_el_reporte_limpia_la_resolucion_manual` |
| E9 | Resolver una conciliación que no existe → 404 | `backend/tests/test_maquina_estados.py::test_resolver_una_conciliacion_inexistente_responde_404` |

## 7. Reenvío idempotente (llave: UUID del timbre)

| # | Regla | Pruebas |
|---|---|---|
| R1 | El mismo CFDI cargado dos veces → 409; no cambia el CFDI, sus reglas, su conciliación ni la bitácora | `backend/tests/test_reenvio_idempotente.py::test_reenviar_el_mismo_cfdi_responde_409_y_no_cambia_nada` |
| R2 | El UUID se normaliza a mayúsculas: en minúsculas es el mismo CFDI | `backend/tests/test_reenvio_idempotente.py::test_reenviar_con_el_uuid_en_minusculas_es_el_mismo_cfdi` |
| R3 | Un rechazado no se «rescata» reenviándolo con el mismo UUID | `backend/tests/test_reenvio_idempotente.py::test_un_cfdi_rechazado_no_se_rescata_reenviandolo` |
| R4 | Cargas concurrentes del mismo UUID: una 201, las demás 409, una sola fila (PostgreSQL) | `backend/tests/test_reenvio_idempotente.py::test_reenvio_concurrente_del_mismo_uuid_deja_una_sola_fila` |
| R5 | Reenviar el lote completo no cambia el resultado del lote | `backend/tests/test_paridad_golden.py::test_reenviar_el_lote_completo_es_idempotente` |

## 8. Acceso por rol y frontera por agencia · `backend/app/api/deps.py`

| # | Regla | Pruebas |
|---|---|---|
| S1 | La agencia carga sólo CFDIs emitidos por su RFC (otro → 403, nada se archiva) | `backend/tests/test_autorizacion.py::test_agencia_carga_sus_propios_cfdis`, `backend/tests/test_autorizacion.py::test_agencia_no_carga_cfdis_emitidos_por_otra` |
| S2 | La agencia sólo lista lo suyo (también en el conteo X-Total-Count) | `backend/tests/test_autorizacion.py::test_agencia_solo_lista_lo_suyo` |
| S3 | La agencia NO ve el detalle ni el XML de otra agencia (403) | `backend/tests/test_autorizacion.py::test_agencia_no_ve_el_detalle_ni_el_xml_de_otra` |
| S4 | Rol AGENCIA sin agencia asignada no ve ni carga nada (jamás «todo») | `backend/tests/test_autorizacion.py::test_agencia_sin_agencia_asignada_no_ve_ni_carga_nada` |
| S5 | La agencia no entra a excepciones, resolución, tablero, exportación ni bitácora (403) | `backend/tests/test_autorizacion.py::test_agencia_no_entra_a_la_operacion` |
| S6 | El analista ve todas las agencias y su XML | `backend/tests/test_autorizacion.py::test_analista_ve_todas_las_agencias` |
| S7 | El analista carga a nombre de una agencia del padrón; un emisor fuera del padrón → 422 sin archivar | `backend/tests/test_autorizacion.py::test_analista_carga_a_nombre_de_una_agencia_del_padron`, `backend/tests/test_autorizacion.py::test_analista_no_carga_cfdis_de_un_emisor_fuera_del_padron` |
| S8 | Analista y administrador operan; el administrador no carga comprobantes | `backend/tests/test_autorizacion.py::test_analista_y_admin_operan`, `backend/tests/test_autorizacion.py::test_admin_no_carga_comprobantes` |
| S9 | Sin token, token alterado, vencido, con `alg: none` o de usuario inactivo → 401 | `backend/tests/test_autorizacion.py::test_sin_token_valido_responde_401`, `backend/tests/test_autorizacion.py::test_token_con_firma_alterada_responde_401`, `backend/tests/test_autorizacion.py::test_token_con_algoritmo_none_responde_401`, `backend/tests/test_autorizacion.py::test_token_expirado_responde_401`, `backend/tests/test_autorizacion.py::test_usuario_inactivo_responde_401_aunque_su_token_sea_valido` |
| S10 | El rol se relee de la base en cada petición (un cambio de rol surte efecto sin esperar al token) | `backend/tests/test_autorizacion.py::test_el_rol_se_relee_de_la_base_en_cada_peticion` |
| S11 | Login: correo sin distinguir mayúsculas ni espacios; el error no distingue la causa y queda en bitácora | `backend/tests/test_autorizacion.py::test_login_correcto_entrega_un_token_que_sirve`, `backend/tests/test_autorizacion.py::test_login_fallido_no_distingue_la_causa_y_queda_en_bitacora` |

## 9. Operación del analista: cola, tablero, exportación y bitácora · `backend/app/api/routers_operacion.py`

| # | Regla | Pruebas |
|---|---|---|
| O1 | La cola de excepciones son los CFDIs EN_EXCEPCION con su conciliación | `backend/tests/test_maquina_estados.py::test_resolver_sin_aceptar_deja_el_cfdi_en_la_cola`, `backend/tests/e2e/test_flujo_api_por_rol.py::test_quincena_completa_por_rol` |
| O2 | El listado filtra por estado, periodo y resultado; X-Total-Count no se pagina | `backend/tests/test_carga_y_consulta.py::test_el_listado_filtra_por_estado_periodo_y_resultado` |
| O3 | El tablero trae todas las llaves de estado y resultado aunque valgan cero | `backend/tests/test_carga_y_consulta.py::test_el_tablero_trae_todas_las_llaves_aunque_valgan_cero`, `backend/tests/e2e/test_flujo_api_por_rol.py::test_quincena_completa_por_rol` |
| O4 | La exportación CSV trae uuid, rfc, periodo, total, resultado, diferencia, estado y la regla que decidió (o las reglas fiscales reprobadas) de cada CFDI | `backend/tests/e2e/test_flujo_api_por_rol.py::test_quincena_completa_por_rol`, `backend/tests/test_paridad_golden.py::test_paridad_del_lote_contra_el_golden` |
| O5 | Bitácora: login, carga, resolución y exportación quedan con su actor; se lee del más reciente al más antiguo | `backend/tests/e2e/test_flujo_api_por_rol.py::test_quincena_completa_por_rol` |

## 10. Paridad contra el oráculo (N08b) y contrato (N07)

El lote golden `backend/tests/golden/lote_2026_09/` (25 CFDIs sintéticos, incluidas variantes reales del CFDI
4.0; el reporte de venta de cada periodo con su encabezado; el resultado esperado POR CFDI y POR REGLA; y las
cifras de control de cada corrida) lo escribe `generar_lote.py` desde un **guion declarado a mano** que se
contrasta con una segunda lectura de estas reglas escrita aparte (no usa `app.services`). La operación se
reproduce por la API: el analista carga los reportes, cada agencia sube sus XML, el analista corre la
conciliación de cada periodo y exporta el corte. Comparación por **multiconjunto** con llave UUID (nunca
posicional) + cifras control: conteo, sumas en `Decimal`, conteos por estado/resultado/regla y hash del lote.

Medición vigente (25-nov-2026): **coincide en 25 de 25 CFDIs**; por regla fiscal, 25 de 25 en cada una de las
13; por regla de decisión: EXACTA 6/6, EN_TOLERANCIA 4/4, FUERA_DE_TOLERANCIA 4/4, SIN_REPORTE 2/2,
REPORTE_YA_CONCILIADO 1/1, y los 8 rechazos con su regla (TOTALES_COHERENTES 2/2, MONEDA_MXN 2/2,
CONCEPTOS_CUADRAN, ESTRUCTURA_CFDI40, RFC_RECEPTOR_ESPERADO y TIPO_INGRESO 1/1); las 3 corridas registran las
cifras del oráculo y cuadran.

| # | Regla | Pruebas |
|---|---|---|
| P1 | El golden corresponde a su guion byte a byte y sus cifras control cuadran con sus filas | `backend/tests/test_paridad_golden.py::test_el_golden_esta_al_dia_con_su_guion`, `backend/tests/test_paridad_golden.py::test_las_cifras_control_cuadran_con_las_filas_del_golden` |
| P2 | La salida del sistema para el lote es igual al golden (decisión y regla de cada CFDI, y cifras control) | `backend/tests/test_paridad_golden.py::test_paridad_del_lote_contra_el_golden` |
| P3 | El orden de carga sólo decide cuál de dos duplicados se concilia (el primero que llega); conteos e importes no cambian. El comparador no es posicional y cuenta duplicados | `backend/tests/test_paridad_golden.py::test_el_orden_de_carga_solo_decide_cual_de_los_duplicados_se_concilia`, `backend/tests/test_paridad_golden.py::test_el_comparador_es_por_multiconjunto_y_no_posicional`, `backend/tests/test_paridad_golden.py::test_el_comparador_normaliza_separador_de_miles_bom_y_mayusculas` |
| P4 | CONTROL NEGATIVO: un golden alterado produce exactamente las diferencias sembradas | `backend/tests/test_paridad_golden.py::test_control_negativo_un_golden_alterado_se_detecta` |
| P5 | CONTROL NEGATIVO: un reporte de venta alterado se detecta en esa fila, en su regla de decisión (3 de 4) y en las cifras control | `backend/tests/test_paridad_golden.py::test_control_negativo_un_reporte_de_venta_alterado_se_detecta` |
| P6 | El contrato OpenAPI versionado está al día y cada operación está documentada | `backend/tests/test_openapi.py::test_el_contrato_versionado_esta_al_dia`, `backend/tests/test_openapi.py::test_cada_operacion_esta_documentada` |
| P7 | La coincidencia es completa POR REGLA: cada una de las 13 reglas fiscales y cada regla de decisión | `backend/tests/test_paridad_golden.py::test_la_coincidencia_es_completa_en_cada_regla_fiscal_y_de_decision` |
| P8 | CONTROL NEGATIVO: un oráculo por regla alterado en UNA regla de UN CFDI se detecta sólo ahí (24 de 25) | `backend/tests/test_paridad_golden.py::test_control_negativo_un_oraculo_por_regla_alterado_se_detecta_en_esa_regla` |
| P9 | Cada corrida registra las cifras de control que calculó el oráculo, sin descuadres | `backend/tests/test_paridad_golden.py::test_cada_corrida_registra_las_cifras_de_control_del_oraculo` |
| P10 | El reporte que llega después de los CFDIs da el mismo resultado (la corrida concilia lo pendiente) | `backend/tests/test_paridad_golden.py::test_el_reporte_que_llega_despues_de_los_cfdis_da_el_mismo_resultado` |
| P11 | CONTROL NEGATIVO: un reporte del lote que no cuadra con su encabezado se rechaza completo | `backend/tests/test_paridad_golden.py::test_control_negativo_un_reporte_que_no_cuadra_se_rechaza_completo` |
| P12 | Reenviar el lote completo (CFDIs y reportes) no cambia nada ni duplica | `backend/tests/test_paridad_golden.py::test_reenviar_el_lote_completo_es_idempotente` |

## 11. Invariantes entre corridas

Lo que una sola corrida no ve: la SEGUNDA pasada (con reglas nuevas, un comprobante repetido o un reporte
recargado) no puede deshacer lo que la primera ya resolvió.

| # | Invariante | Pruebas |
|---|---|---|
| INV1 | Re-conciliar nunca saca de CONCILIADO a un comprobante: con reglas más estrictas el motor lanza `ReduceLoConciliado` y no cambia nada | `backend/tests/test_invariantes.py::test_reconciliar_con_reglas_mas_estrictas_no_baja_un_conciliado` |
| INV2 | El motor no sobrescribe una aceptación manual: conserva método, responsable y nota (antes la regresaba a la cola y borraba quién la aceptó) | `backend/tests/test_invariantes.py::test_reconciliar_no_deshace_la_aceptacion_del_analista` |
| INV3 | Un reporte no concilia dos comprobantes; el dueño del reporte lo conserva al re-conciliar | `backend/tests/test_invariantes.py::test_dos_cfdis_del_mismo_importe_no_se_concilian_contra_el_mismo_reporte`, `backend/tests/test_invariantes.py::test_el_cfdi_que_ya_concilia_su_reporte_lo_conserva_al_reconciliar` |
| INV4 | Recargar el mismo CFDI no duplica nada (ver R1–R5) | `backend/tests/test_reenvio_idempotente.py::test_reenviar_el_mismo_cfdi_responde_409_y_no_cambia_nada`, `backend/tests/test_paridad_golden.py::test_reenviar_el_lote_completo_es_idempotente` |
| INV5 | Recargar el mismo reporte de venta (aunque cambie su referencia o el orden de sus líneas) devuelve la carga original y no duplica líneas ni cargas | `backend/tests/test_reportes_y_corridas.py::test_recargar_el_mismo_reporte_no_duplica_nada`, `backend/tests/test_reportes_y_corridas.py::test_reporte_y_corrida_por_la_api` |
| INV6 | Una corrida con reglas que sacarían de CONCILIADO a algún comprobante se DETIENE: no aplica nada, queda registrada con la lista de lo que se perdería y la API responde 409 | `backend/tests/test_reportes_y_corridas.py::test_con_reglas_mas_estrictas_la_corrida_se_detiene_y_no_suelta_resultados`, `backend/tests/test_reportes_y_corridas.py::test_reporte_y_corrida_por_la_api` |
| INV7 | Re-procesar el periodo sin cambios da las mismas cifras y no duplica conciliaciones; las aceptaciones manuales se conservan | `backend/tests/test_reportes_y_corridas.py::test_reprocesar_el_periodo_sin_cambios_da_las_mismas_cifras_y_no_duplica`, `backend/tests/test_reportes_y_corridas.py::test_la_corrida_conserva_las_aceptaciones_manuales` |
| INV8 | En la corrida, lo ya conciliado conserva su reporte: el turno lo da el estado, no el id | `backend/tests/test_reportes_y_corridas.py::test_el_que_ya_esta_conciliado_conserva_su_reporte_aunque_un_pendiente_anterior_tambien_cuadre` |

## 12. Reporte de venta, corrida por periodo y cifras de control · `backend/app/services/reportes.py`, `corridas.py`

El reporte de venta llega por periodo con su ENCABEZADO (total de comisión y número de líneas) y sus LÍNEAS
(una por agencia): `POST /api/reportes-venta`. La corrida (`POST /api/periodos/{periodo}/conciliar`) vuelve a
pasar el periodo por el motor y registra sus cifras de control en `corridas_conciliacion` (`GET /api/corridas`).
Las cifras son una función PURA del dominio (`cifras_de_control`); cada cuadre tiene un caso que lo rompe a
propósito.

| # | Regla | Pruebas |
|---|---|---|
| RV1 | Un reporte se guarda sólo si sus líneas suman el total declarado, llegan todas las declaradas, ninguna agencia se repite, no hay comisiones negativas y el periodo es AAAA-MM-P1/P2; si no, se rechaza COMPLETO (422 con los descuadres) | `backend/tests/test_reportes_y_corridas.py::test_un_reporte_que_cuadra_se_guarda_con_su_encabezado`, `backend/tests/test_reportes_y_corridas.py::test_un_reporte_que_no_cuadra_se_rechaza_completo` |
| RV2 | Una línea de una agencia que ya tiene comisión en el periodo (de otra carga) rechaza el reporte completo (409): corregir una comisión no lo decide una carga | `backend/tests/test_reportes_y_corridas.py::test_un_reporte_que_contradice_lo_cargado_se_rechaza_sin_tocar_nada` |
| RV3 | Varios reportes complementarios del periodo suman; el periodo cuadra contra lo que declararon sus cargas | `backend/tests/test_reportes_y_corridas.py::test_dos_reportes_complementarios_del_periodo_cuadran_contra_lo_que_declararon` |
| RV4 | Cargar reportes y correr el periodo es sólo de analista y administrador; el periodo malformado es 422 | `backend/tests/test_reportes_y_corridas.py::test_reporte_y_corrida_por_la_api` |
| CO1 | La corrida re-concilia lo que esperaba su reporte y registra cifras que cuadran (conteos e importes escritos a mano en la prueba) | `backend/tests/test_reportes_y_corridas.py::test_la_corrida_concilia_lo_que_esperaba_su_reporte_y_sus_cifras_cuadran` |
| CO2 | Un periodo sin comprobantes cuadra en cero (sin `IN ()` vacío) | `backend/tests/test_reportes_y_corridas.py::test_la_corrida_de_un_periodo_vacio_cuadra_en_cero` |

### Cifras de control por corrida

`recibidos = cargados − rechazados`. Con K3 y K4 el importe conciliado cuadra contra ambos lados:
`importe conciliado (CFDI) − conciliado sin reporte − Σ diferencias = importe conciliado (reporte)`.

| # | Cuadre | Pruebas |
|---|---|---|
| K0 | Un periodo que cuadra da sus conteos e importes y ningún descuadre; el importe conciliado cuadra contra ambos lados | `backend/tests/test_cifras_control.py::test_un_periodo_que_cuadra_da_sus_cifras_y_ningun_descuadre`, `backend/tests/test_cifras_control.py::test_el_importe_conciliado_cuadra_contra_ambos_lados` |
| K1 | conciliados + excepciones + pendientes = recibidos (un estado fuera del ciclo lo rompe) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K2 | Todo CFDI dictaminado tiene su conciliación | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K3 | Lado reporte, CFDI por CFDI: total − diferencia registrada = comisión VIGENTE (detecta conciliaciones viejas tras corregir un reporte) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K4 | Un reporte concilia a lo más un comprobante | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K5 | El reporte conciliado es de la agencia y el periodo del CFDI | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K7 | Σ líneas del reporte del periodo = Σ totales declarados por sus cargas (líneas sin carga también es descuadre) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe`, `backend/tests/test_reportes_y_corridas.py::test_dos_reportes_complementarios_del_periodo_cuadran_contra_lo_que_declararon` |
| K8 | Cada CFDI recibido cuadra por dentro (conceptos = SubTotal; desglose = Total, las mismas funciones de V8/V17) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |

## 13. Integración contra PostgreSQL real: concurrencia, traducciones del ORM y migraciones

SQLite serializa toda escritura y compara un ENUM como texto: lo que sigue sólo se prueba de verdad en
PostgreSQL (en el CI es obligatorio, `FM_EXIGIR_POSTGRES=1`). Las de concurrencia son deterministas: la primera
transacción retiene su candado; sin el `FOR UPDATE` la segunda cae en la trampa (se comprobó quitándolo).

| # | Regla | Pruebas |
|---|---|---|
| PG1 | Dos cargas simultáneas que cuadran con el MISMO reporte: una concilia y la otra va a excepción (`FOR UPDATE` sobre el reporte; sin él, ambas conciliaban) | `backend/tests/test_integracion_postgres.py::test_dos_cargas_simultaneas_que_cuadran_con_el_mismo_reporte_concilian_una` |
| PG2 | Dos cargas simultáneas del mismo reporte dejan una sola carga y una sola línea (llave única de la huella) | `backend/tests/test_integracion_postgres.py::test_dos_cargas_simultaneas_del_mismo_reporte_dejan_una_sola_carga` |
| PG3 | Dos corridas simultáneas del periodo se serializan (`FOR UPDATE` sobre los CFDIs; sin él, la segunda reventaba con la llave única de `conciliaciones.cfdi_id`) | `backend/tests/test_integracion_postgres.py::test_dos_corridas_simultaneas_del_periodo_se_serializan` |
| PG4 | Un valor de ENUM mal escrito se rechaza con 422 antes de llegar a la base (en PostgreSQL sería un 500) | `backend/tests/test_integracion_postgres.py::test_un_valor_de_enum_mal_escrito_se_rechaza_antes_de_llegar_a_la_base` |
| PG5 | `IN ()` vacío: no se consulta | `backend/tests/test_integracion_postgres.py::test_un_in_vacio_no_consulta_y_no_falla`, `backend/tests/test_reportes_y_corridas.py::test_la_corrida_de_un_periodo_vacio_cuadra_en_cero` |
| PG6 | Las cifras de la corrida son enteros (un `sum()` de BIGINT en PostgreSQL es NUMERIC) | `backend/tests/test_integracion_postgres.py::test_las_cifras_de_la_corrida_salen_de_la_base_como_enteros` |
| PG7 | Ninguna consulta usa LIKE sin escapar (hoy no hay ninguna; si alguien agrega una, debe escapar «_» y «%») | `backend/tests/test_integracion_postgres.py::test_ninguna_consulta_usa_like_sin_escapar` |
| PG8 | De la primera versión a la última: el esquema del 19-nov + los bloques SQL del RUNBOOK tal cual + `create_all` = el esquema que crea el código desde cero, y los datos sobreviven | `backend/tests/test_esquema_postgres.py::test_el_runbook_trae_las_migraciones_en_orden`, `backend/tests/test_esquema_postgres.py::test_de_la_primera_version_a_la_ultima_por_las_migraciones_del_runbook` |
| PG9 | La API no arranca si a la base le falta una columna o tiene otro tipo (antes arrancaba y respondía 500 al tocar la columna nueva) | `backend/tests/test_esquema_postgres.py::test_una_base_sin_su_migracion_se_detecta_antes_de_atender`, `backend/tests/test_esquema_postgres.py::test_la_api_no_arranca_con_un_esquema_desactualizado` |

## 14. Configuración por ambiente · `backend/app/core/config.py`

`FM_AMBIENTE` (desarrollo | pruebas | produccion) sólo dice contra qué se revisa la configuración al arrancar;
`python -m app.core.config` lista adónde va cada cosa (base, firma de tokens, CORS, receptor, tolerancias).
FiscalMatch no envía correo ni tiene agendas: no hay destinatarios por ambiente.

| # | Regla | Pruebas |
|---|---|---|
| CF1 | En producción, una llave de firma del repositorio (por omisión, compose, pruebas, CI) o corta detiene el arranque; las llaves del compose y del CI están listadas como públicas | `backend/tests/test_configuracion.py::test_en_produccion_una_llave_del_repositorio_detiene_el_arranque`, `backend/tests/test_configuracion.py::test_las_llaves_que_viven_en_el_compose_y_el_ci_son_conocidas_como_de_prueba`, `backend/tests/test_configuracion.py::test_la_api_no_arranca_en_produccion_con_la_llave_por_omision` |
| CF2 | En producción no pasa una base local, de pruebas, SQLite ni un ambiente desconocido; una configuración bien hecha no tiene problemas | `backend/tests/test_configuracion.py::test_un_valor_de_prueba_o_de_desarrollo_no_pasa_en_produccion`, `backend/tests/test_configuracion.py::test_una_configuracion_de_produccion_bien_hecha_no_tiene_problemas` |
| CF3 | Al revés: la suite (que borra tablas) no corre contra una base cuyo nombre no lleva «pruebas» | `backend/tests/test_configuracion.py::test_al_reves_la_suite_no_corre_contra_una_base_que_no_es_de_pruebas`, `backend/tests/test_configuracion.py::test_la_suite_corre_con_una_configuracion_de_pruebas_valida` |
| CF4 | En desarrollo se informa sin detener; la lista de destinos no muestra contraseñas ni la llave | `backend/tests/test_configuracion.py::test_en_desarrollo_se_informa_pero_no_se_detiene`, `backend/tests/test_configuracion.py::test_la_lista_de_destinos_dice_adonde_va_cada_cosa_sin_secretos` |

## 15. E2E del portal por rol (Playwright) · `e2e/`

La matriz `e2e/matriz.json` (rol × pantalla × función, con las funciones NEGADAS por rol) manda: cada escenario
que declara se corre en `e2e/portal.e2e.ts` contra la pila local sembrada (`make up && make seed && make e2e`).
Tres modos: **ensayo** (valida la matriz sin navegador), **lectura** (por omisión) y **ejecutar**, que además
corre el único escenario que escribe (E01) y exige `E2E_CANDADO=E01` y un portal local. Evidencia por paso en
`e2e/evidencia/` (el CI la sube como artefacto). Los valores esperados salen del PLAN declarado a mano en
`seed/sembrar.py` y una prueba de Python los recalcula con aritmética propia.

| # | Regla | Pruebas |
|---|---|---|
| N1 | La matriz cubre agencia y analista, pantallas declaradas, funciones negadas, 10–15 escenarios de lectura y UN escenario que escribe, con candado | `backend/tests/test_matriz_portal.py::test_la_matriz_cubre_rol_pantalla_y_funcion_con_un_solo_escenario_que_escribe` |
| N2 | Los usuarios de la matriz y las pistas de acceso del portal son los que crea la siembra (defecto: las pistas apuntaban a usuarios inexistentes y el login daba 401; lo encontró la E2E en L01/L07) | `backend/tests/test_matriz_portal.py::test_los_usuarios_de_la_matriz_son_los_que_crea_la_siembra`, `backend/tests/test_matriz_portal.py::test_las_pistas_de_acceso_del_portal_son_usuarios_de_la_siembra` |
| N3 | Los valores esperados de cada escenario (suma de la agencia, folios, dictámenes, tarjetas, cola, exportación) salen del PLAN de la siembra | `backend/tests/test_matriz_portal.py::test_lo_que_ve_la_agencia_sale_del_plan`, `backend/tests/test_matriz_portal.py::test_las_cifras_del_tablero_salen_del_plan`, `backend/tests/test_matriz_portal.py::test_la_cola_y_la_exportacion_salen_del_plan` |

Escenarios (los corre Playwright; el job `e2e` del CI: lectura y después E01 con su candado):

| Id | Modo | Rol | Pantalla | Pasos | Fuente del valor esperado |
|---|---|---|---|---|---|
| `L01` | lectura | AGENCIA | Acceso | abrir el portal → clic en la pista «Agencia» → Entrar | seed: usuario agencia1 de VIAJES MONTEALBAN SA DE CV |
| `L02` | lectura | AGENCIA | Mis CFDIs | entrar como agencia → leer el encabezado y la tabla | seed: M-EXACTO-04, M-TOLER-01, P-PARCIAL-04, N-NOMATCH-01 y R-RECHAZO-01 (agencia 0) |
| `L03` | lectura | AGENCIA | Mis CFDIs | entrar como agencia → abrir el dictamen de cada comprobante | frontera por agencia (docs/reglas.md S2): sólo ve los de su RFC |
| `L04` | lectura | AGENCIA | Dictamen del comprobante | entrar como agencia → abrir el folio B-1005 | seed: R-RECHAZO-01, Total con $150.00 de más |
| `L05` | lectura | AGENCIA | Dictamen del comprobante | entrar como agencia → abrir el folio A-1003 | seed: P-PARCIAL-04, desviación −$273.50 |
| `L06` | lectura | AGENCIA | Panel de conciliacion | entrar como agencia → buscar el panel, la exportación y la bitácora | docs/reglas.md S5: la agencia no entra a la operación |
| `L07` | lectura | ANALISTA | Acceso | abrir el portal → clic en la pista «Analista» → Entrar | seed: usuario analista1 |
| `L08` | lectura | ANALISTA | Panel de conciliacion | entrar como analista → leer las cuatro tarjetas | seed: 13 MATCH del motor + P-PARCIAL-05 aceptada a mano; 4 PARCIAL y 3 NO_MATCH en la cola |
| `L09` | lectura | ANALISTA | Cola de excepciones | entrar como analista → leer la cola | seed: P-PARCIAL-01..04 y N-NOMATCH-01..03 |
| `L10` | lectura | ANALISTA | Cola de excepciones | entrar como analista → buscar la excepción de ATP081124RB7 en 2026-06-P2 | seed: P-PARCIAL-01, desviación +$125.00 |
| `L11` | lectura | ANALISTA | Resolver excepcion | entrar como analista → Resolver en la primera fila → Aceptar deshabilitado sin nota → Cancelar | la nota es obligatoria (mínimo 5 caracteres) y cancelar no escribe |
| `L12` | lectura | ANALISTA | Panel de conciliacion | entrar como analista → ↓ Exportar CSV | seed: 24 CFDIs; total facturado $185,380.19 |
| `L13` | lectura | ANALISTA | Bitacora | entrar como analista → pestaña Bitacora | seed: bitácora de ejemplo + el inicio de sesión del propio escenario |
| `L14` | lectura | ANALISTA | Acceso | entrar como analista → Salir → recargar | cerrar sesión borra el token: recargar no regresa al panel |
| `E01` | escritura | ANALISTA | Resolver excepcion | entrar como analista → Resolver la excepción de ATP081124RB7 en 2026-06-P2 → escribir la nota → Aceptar | seed: P-PARCIAL-01 pasa a CONCILIADO por criterio humano |

## Lo que NO cubre esta tabla (y por qué)

- **Vigencia real del certificado (V12)**: exige consultar al SAT; el código lo simula y lo declara.
- **Dos CFDIs sin timbre**: la columna `uuid` es única y vacía para ambos, así que el segundo recibe 409 en vez
  del 422 de UUID_PRESENTE. Comportamiento conocido, sin prueba que lo fije a propósito (habría que guardar el
  UUID vacío como NULL; ver RUNBOOK, «Riesgos conocidos»).
- **Varios CFDIs de una agencia en la misma quincena**: el primero que cuadra se queda con el reporte (C9) y el
  resto va a excepción. Si el negocio factura por partes (varios CFDIs que suman la comisión), la regla debe
  cambiar; nadie lo ha dicho y no se supuso.
- **Contra qué importe se concilia un CFDI con retenciones**: el motor compara el Total (C3), que con
  retenciones es NETO. Si la comisión devengada del reporte es BRUTA, un CFDI de persona física bien hecho
  caería en PARCIAL. Es una pregunta de negocio sin oráculo: el lote golden sólo ejerce la regla documentada
  (comisión = Total) y no se escribió ninguna prueba que fije la otra suposición.
- **Redondeo de la suma de conceptos**: se suma en `Decimal` con todos sus decimales y se redondea UNA vez al
  centavo (ADR 0002). La matriz de validaciones del SAT no se pudo consultar (su servidor rechazó la
  conexión); las variantes citan sólo lo verificado en `cfdv40.xsd`, `implocal.xsd` y `catCFDI.xsd`.
