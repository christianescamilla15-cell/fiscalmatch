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
| V6 | RECEPTOR_ESPERADO: en 4.0 coinciden RFC, nombre, régimen fiscal y CP del receptor (mayúsculas y espacios aparte); «a nombre de otro receptor» no se concilia y el detalle dice qué campo difiere (revisión del 25-nov; antes sólo el RFC) | `backend/tests/test_validacion.py::test_rfc_receptor_esperado_falla_si_la_factura_es_para_otro`, `backend/tests/test_validacion.py::test_el_receptor_coincide_en_rfc_nombre_regimen_y_cp_sin_importar_mayusculas_ni_espacios`, `backend/tests/test_validacion.py::test_a_nombre_de_otro_receptor_no_se_concilia_y_dice_por_que` |
| V7 | EMISOR_REGISTRADO: el emisor es una agencia activa del padrón | `backend/tests/test_validacion.py::test_emisor_registrado_falla_con_agencia_fuera_del_padron` |
| V8 | TOTALES_COHERENTES: SubTotal − Descuento + trasladados − retenidos + trasladados locales − retenidos locales = Total, al centavo (definición de Total en `cfdv40.xsd`; antes sólo sumaba SubTotal + trasladados y rechazaba comprobantes bien hechos con retenciones, descuento o impuestos locales) | `backend/tests/test_validacion.py::test_totales_coherentes_falla_cuando_no_suma`, `backend/tests/test_bordes_importes.py::test_cada_importe_del_xml_se_redondea_por_separado`, `backend/tests/test_variantes_cfdi40.py::test_variante_bien_formada_del_cfdi40_pasa_todas_las_reglas`, `backend/tests/test_variantes_cfdi40.py::test_variante_defectuosa_del_cfdi40_falla_solo_su_regla`, `backend/tests/test_variantes_cfdi40.py::test_un_cfdi_con_retenciones_y_descuento_se_carga_y_concilia_base_contra_base` |
| V9 | MONEDA_MXN: las comisiones se liquidan sólo en pesos (no aplica a P ni T) | `backend/tests/test_validacion.py::test_moneda_mxn_falla_con_divisa_extranjera`, `backend/tests/test_variantes_cfdi40.py::test_un_complemento_de_pago_es_valido_pero_no_se_rechaza_por_moneda_ni_importe` |
| V10 | IMPORTE_POSITIVO: Total > 0 (no aplica a P ni T, que van en cero) | `backend/tests/test_validacion.py::test_importe_positivo_falla_con_total_en_cero`, `backend/tests/test_validacion.py::test_importe_positivo_falla_con_total_negativo`, `backend/tests/test_variantes_cfdi40.py::test_un_complemento_de_pago_es_valido_pero_no_se_rechaza_por_moneda_ni_importe` |
| V11 | SELLO_PRESENTE: Sello y Certificado no vacíos | `backend/tests/test_validacion.py::test_sello_presente_falla_sin_sello`, `backend/tests/test_validacion.py::test_sello_presente_falla_con_certificado_vacio` |
| V12 | CERTIFICADO_VIGENTE: SIMULACIÓN, sólo la forma (20 dígitos) y lo dice en el detalle | `backend/tests/test_validacion.py::test_certificado_vigente_falla_si_no_trae_20_digitos`, `backend/tests/test_validacion.py::test_certificado_vigente_declara_que_es_una_simulacion` |
| V13 | Una lista vacía de resultados NO aprueba (no se falla abierto) | `backend/tests/test_validacion.py::test_aprobado_exige_que_todas_pasen`, `backend/tests/test_validacion.py::test_aprobado_no_falla_abierto_con_lista_vacia` |
| V14 | El parseo es fiel: extrae sin corregir; Serie/Folio ausentes son NULL e impuestos ausentes valen 0 | `backend/tests/test_validacion.py::test_parseo_extrae_los_campos_del_comprobante`, `backend/tests/test_validacion.py::test_serie_y_folio_ausentes_quedan_en_none`, `backend/tests/test_validacion.py::test_impuestos_ausentes_valen_cero` |
| V16 | TIPO_COMPROBANTE (`catCFDI.xsd`): I y E se concilian (E contra las líneas negativas); P y T son válidos y quedan NO_CONCILIABLE con motivo (no es un rechazo); N se rechaza (revisión del 25-nov; antes sólo I y una E se rechazaba) | `backend/tests/test_variantes_cfdi40.py::test_variante_defectuosa_del_cfdi40_falla_solo_su_regla`, `backend/tests/test_variantes_cfdi40.py::test_variante_bien_formada_del_cfdi40_pasa_todas_las_reglas`, `backend/tests/test_variantes_cfdi40.py::test_un_complemento_de_pago_es_valido_pero_no_se_rechaza_por_moneda_ni_importe`, `backend/tests/test_variantes_cfdi40.py::test_p_y_t_quedan_no_conciliables_con_motivo_y_no_como_rechazo` |
| V17 | CONCEPTOS_CUADRAN: la suma de los importes de los conceptos (en `Decimal`, con sus seis decimales, redondeada una vez al centavo) = SubTotal, y la suma de sus descuentos = Descuento (`cfdv40.xsd`; antes no se revisaba) | `backend/tests/test_variantes_cfdi40.py::test_variante_defectuosa_del_cfdi40_falla_solo_su_regla`, `backend/tests/test_variantes_cfdi40.py::test_variante_bien_formada_del_cfdi40_pasa_todas_las_reglas` |
| V18 | El parseo extrae tipo, Descuento, TotalImpuestosRetenidos, impuestos locales (`TotaldeTraslados`/`TotaldeRetenciones`) y la suma de conceptos tal como vienen | `backend/tests/test_variantes_cfdi40.py::test_el_parseo_extrae_descuento_retenciones_impuestos_locales_y_conceptos` |
| V19 | El parseo extrae MetodoPago y FormaPago (`catCFDI.xsd`: c_MetodoPago PUE/PPD; c_FormaPago incluye 99) | `backend/tests/test_validacion.py::test_el_parseo_extrae_metodo_y_forma_de_pago` |
| V20 | El UUID es el del TimbreFiscalDigital aunque un cfdi:CfdiRelacionado (con el UUID de OTRO comprobante) venga antes; las relaciones se guardan por UUID | `backend/tests/test_validacion.py::test_el_uuid_es_el_del_timbre_aunque_un_cfdi_relacionado_venga_antes`, `backend/tests/test_invariantes.py::test_el_original_sustituye_al_registro_previo_en_el_mismo_registro` |
| V15 | El parseo sólo falla con un documento ilegible: XML mal formado o vacío, raíz distinta, sin Emisor, importe o fecha ilegible | `backend/tests/test_validacion.py::test_parseo_falla_con_xml_mal_formado`, `backend/tests/test_validacion.py::test_parseo_falla_con_xml_vacio`, `backend/tests/test_validacion.py::test_parseo_falla_si_la_raiz_no_es_comprobante`, `backend/tests/test_validacion.py::test_parseo_falla_sin_nodo_emisor`, `backend/tests/test_validacion.py::test_parseo_falla_con_importe_no_numerico`, `backend/tests/test_validacion.py::test_parseo_falla_con_fecha_invalida` |

## 2. Carga y archivo · `backend/app/api/routers_cfdi.py`

| # | Regla | Pruebas |
|---|---|---|
| A1 | Sólo archivos `.xml` no vacíos e interpretables como CFDI; si no, 400 y no se archiva nada | `backend/tests/test_carga_y_consulta.py::test_carga_de_un_archivo_inservible_responde_400_y_no_archiva` |
| A2 | Un CFDI rechazado SÍ se archiva (RECHAZADO) con sus 13 reglas y su evento de bitácora; responde 422 con las reglas fallidas | `backend/tests/test_carga_y_consulta.py::test_un_cfdi_rechazado_se_archiva_con_su_desglose_y_su_bitacora` |
| A3 | Sólo un CFDI validado se concilia; el rechazado no tiene conciliación | `backend/tests/test_carga_y_consulta.py::test_un_cfdi_rechazado_se_archiva_con_su_desglose_y_su_bitacora`, `backend/tests/test_paridad_golden.py::test_paridad_del_lote_contra_el_golden` |
| A4 | El XML original se guarda y se devuelve byte por byte, como adjunto `application/xml` | `backend/tests/test_carga_y_consulta.py::test_el_xml_original_se_devuelve_byte_por_byte` |
| A5 | Se acepta XML en UTF-8 (con o sin BOM) y en Latin-1 | `backend/tests/test_carga_y_consulta.py::test_un_xml_en_latin1_se_acepta` |
| A6 | La carga NO concilia: el CFDI queda VALIDADO hasta la corrida de su periodo (así el resultado no depende del orden de carga) | `backend/tests/test_reportes_y_corridas.py::test_la_corrida_concilia_lo_que_esperaba_su_reporte_y_sus_cifras_cuadran`, `backend/tests/e2e/test_flujo_api_por_rol.py::test_quincena_completa_por_rol` |
| A7 | P y T se archivan NO_CONCILIABLE (201) con su motivo y la corrida no los toca | `backend/tests/test_variantes_cfdi40.py::test_p_y_t_quedan_no_conciliables_con_motivo_y_no_como_rechazo` |
| A8 | Ingesta idempotente por UUID: el original sustituye al REGISTRO PREVIO (metadatos) en el MISMO registro y conserva sus relaciones (bitácora, cancelación, relaciones por UUID); un registro de otro emisor no lo sustituye cualquiera | `backend/tests/test_invariantes.py::test_el_original_sustituye_al_registro_previo_en_el_mismo_registro`, `backend/tests/test_invariantes.py::test_un_previo_cancelado_sigue_cancelado_cuando_llega_su_original`, `backend/tests/test_invariantes.py::test_un_previo_de_otro_emisor_no_lo_sustituye_cualquiera` |

## 3. Conciliación · `backend/app/services/conciliacion.py`

| # | Regla | Pruebas |
|---|---|---|
| C1 | Sólo son candidatas las líneas del MISMO periodo y RFC de la agencia: un CFDI ampara un solo periodo, nunca uno anterior a su emisión | `backend/tests/test_conciliacion.py::test_periodo_distinto_no_matchea`, `backend/tests/test_conciliacion.py::test_rfc_distinto_no_matchea`, `backend/tests/test_invariantes.py::test_un_cfdi_ampara_un_solo_periodo_y_nunca_uno_anterior_a_su_emision` |
| C2 | Sin reporte del periodo → NO_MATCH (diferencia 0, sin reporte) | `backend/tests/test_conciliacion.py::test_sin_candidatos_es_no_match` |
| C3 | \|monto comparado − \|comisión\|\| ≤ umbral → MATCH; exacto o dentro de tolerancia (el monto comparado es la base o el Total, ver C15) | `backend/tests/test_conciliacion.py::test_match_exacto`, `backend/tests/test_conciliacion.py::test_dentro_de_tolerancia_absoluta`, `backend/tests/test_conciliacion.py::test_dentro_de_tolerancia_porcentual_importe_grande` |
| C4 | \|diferencia\| > umbral → PARCIAL | `backend/tests/test_conciliacion.py::test_fuera_de_tolerancia_es_parcial` |
| C5 | Umbral = max(tolerancia absoluta, comisión × porcentaje), ambos bordes inclusivos | `backend/tests/test_bordes_importes.py::test_tolerancia_absoluta_es_inclusiva`, `backend/tests/test_bordes_importes.py::test_tolerancia_porcentual_es_inclusiva` |
| C6 | La diferencia conserva el signo (+ factura de más, − de menos) | `backend/tests/test_conciliacion.py::test_diferencia_negativa_conserva_el_signo` |
| C7 | Una agencia puede tener varias líneas en el periodo: se elige la de menor diferencia absoluta | `backend/tests/test_conciliacion.py::test_varios_candidatos_toma_el_mas_cercano` |
| C8 | Los importes del motivo se escriben como pesos con separador de miles y signo al frente | `backend/tests/test_conciliacion.py::test_pesos_formatea_con_separador_de_miles_y_signo` |
| C9 | Una línea la ampara a lo más UN comprobante: si ya la ampara un par vigente, o uno más cercano de la misma corrida, el que también cuadra va a excepción (REPORTE_YA_CONCILIADO, con el UUID del otro); al aceptar a mano no se puede tomar una línea ocupada (409) | `backend/tests/test_conciliacion.py::test_un_reporte_que_ya_concilia_otro_cfdi_manda_el_segundo_a_excepcion`, `backend/tests/test_conciliacion.py::test_entre_varios_reportes_se_prefiere_el_libre`, `backend/tests/test_invariantes.py::test_dos_cfdis_del_mismo_importe_nunca_se_concilian_ambos_contra_una_linea`, `backend/tests/test_invariantes.py::test_la_linea_que_libera_una_cancelacion_la_toma_el_que_esperaba`, `backend/tests/test_invariantes.py::test_el_motivo_que_recibe_el_analista_es_cierto` |
| C10 | Cada veredicto guarda la regla que lo decidió (EXACTA, EN_TOLERANCIA, FUERA_DE_TOLERANCIA, SIN_REPORTE, REPORTE_YA_CONCILIADO, EMPATE, IVA_DISTINTO, METODO_PAGO, BAJA_MANUAL, CANCELADO_SAT); se guarda como texto, no como ENUM nativo | `backend/tests/test_conciliacion.py::test_cada_veredicto_declara_la_regla_que_lo_decidio`, `backend/tests/test_invariantes.py::test_cada_corrida_guarda_las_reglas_con_que_se_calculo_su_foto` |
| C11 | EMPATE: si un CFDI cuadra igual con 2+ líneas, o 2+ CFDIs compiten igual por la misma línea, van a revisión manual sin línea; el motor nunca toma «la primera». El motivo nombra las líneas en que cabe y con quién compite, sin decir que cuadran igual. El analista elige la línea al aceptar | `backend/tests/test_conciliacion.py::test_un_cfdi_que_cuadra_igual_con_dos_lineas_va_a_revision_y_no_toma_la_primera`, `backend/tests/test_conciliacion.py::test_el_empate_fuera_de_tolerancia_tampoco_elige_linea`, `backend/tests/test_invariantes.py::test_el_reparto_esperado_del_caso_de_permutaciones`, `backend/tests/test_invariantes.py::test_dos_cfdis_del_mismo_importe_nunca_se_concilian_ambos_contra_una_linea`, `backend/tests/test_invariantes.py::test_el_motivo_que_recibe_el_analista_es_cierto` |
| C12 | IVA_DISTINTO: con la base BASE, el IVA trasladado se verifica APARTE contra base × tasa (FM_TASA_IVA), con un centavo de redondeo por concepto; si no coincide, va a excepción aunque la base cuadre | `backend/tests/test_base_y_banderas.py::test_un_iva_distinto_del_esperado_va_a_excepcion_aunque_la_base_cuadre`, `backend/tests/test_base_y_banderas.py::test_el_iva_tolera_un_centavo_de_redondeo_por_concepto`, `backend/tests/test_base_y_banderas.py::test_el_iva_esperado_usa_la_tasa_configurada_y_redondea_la_mitad_hacia_arriba` |
| C13 | METODO_PAGO (bandera FM_REGLA_VETO_METODO_PAGO, APAGADA): encendida, sólo concilia un PUE con forma de pago definida; PPD o la forma 99 vetan la relación | `backend/tests/test_base_y_banderas.py::test_la_regla_de_metodo_de_pago_veta_la_relacion_solo_si_esta_encendida`, `backend/tests/test_paridad_golden.py::test_con_la_bandera_de_metodo_de_pago_solo_cambia_lo_que_el_oraculo_dice` |
| C14 | Signo: I ampara líneas POSITIVAS (comisiones); E (nota de crédito) ampara las NEGATIVAS (devoluciones o ajustes) contra \|comisión\|; nunca se cruzan; una línea en cero no la ampara nada | `backend/tests/test_conciliacion.py::test_el_tipo_decide_el_signo_de_la_linea_que_ampara` |
| C15 | Base de comparación (ADR 0006): por omisión BASE (SubTotal − Descuento contra la comisión); NETO (bandera FM_BASE_CONCILIACION) compara el Total contra la comisión neta y no verifica el IVA | `backend/tests/test_base_y_banderas.py::test_por_omision_se_concilia_base_contra_base`, `backend/tests/test_base_y_banderas.py::test_con_neto_se_compara_el_total_contra_la_comision_neta`, `backend/tests/test_base_y_banderas.py::test_con_neto_no_se_verifica_el_iva`, `backend/tests/test_base_y_banderas.py::test_una_persona_fisica_con_retencion_ya_no_cae_en_falso_descuadre` |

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

Criterio (ADR 0004, revisado el 25-nov): `cfdv40.xsd` define Fecha como hora LOCAL del lugar de expedición, sin
zona (patrón `t_FechaH`). Es una fecha local ingenua: decide la parte de fecha, sin convertir a UTC ni a la zona del
centro (el comprobante puede venir de Quintana Roo o Baja California). Días 1–15 → P1.

| # | Regla | Pruebas |
|---|---|---|
| F1 | Periodo = AAAA-MM-P1 (días 1–15) o P2 (16 al fin de mes), derivado de la fecha, nunca capturado | `backend/tests/test_bordes_fechas.py::test_periodo_quincenal` |
| F2 | Último segundo del 15 es P1 y primer segundo del 16 es P2; fin de mes, de año y bisiesto; un CFDI expedido a las 23:30 del 15 (hora local) concilia en P1 | `backend/tests/test_bordes_fechas.py::test_la_fecha_es_hora_local_y_decide_la_parte_de_fecha`, `backend/tests/test_bordes_fechas.py::test_un_cfdi_expedido_al_final_del_15_concilia_en_p1` |
| F3 | Un sufijo de zona (fuera del patrón del SAT) no mueve el día: decide la parte de fecha (antes se convertía a la hora del centro y podía cambiar de quincena) | `backend/tests/test_bordes_fechas.py::test_un_sufijo_de_zona_no_mueve_el_dia` |

## 6. Estados del CFDI (máquina de estados) · `ORIGENES_PERMITIDOS`

```
carga ──▶ VALIDADO (I/E) | NO_CONCILIABLE (P/T) | RECHAZADO (terminal)
VALIDADO / EN_EXCEPCION ──corrida──▶ CONCILIADO (MATCH) | EN_EXCEPCION (PARCIAL, NO_MATCH)
EN_EXCEPCION ──resolver(aceptar)──▶ CONCILIADO · ──resolver(no aceptar)──▶ EN_EXCEPCION
CONCILIADO ──baja (persona, motivo)──▶ EN_EXCEPCION
RECIBIDO / VALIDADO / CONCILIADO / EN_EXCEPCION / NO_CONCILIABLE ──cancelar (SAT)──▶ CANCELADO (terminal)
```

| # | Regla | Pruebas |
|---|---|---|
| E1 | Cada operación declara de qué estados parte; lo no declarado es transición inválida | `backend/tests/test_maquina_estados.py::test_cada_operacion_declara_estados_de_origen_existentes`, `backend/tests/test_maquina_estados.py::test_transiciones_por_operacion` |
| E2 | VALIDADO → CONCILIADO si MATCH; → EN_EXCEPCION si PARCIAL o NO_MATCH | `backend/tests/test_maquina_estados.py::test_validado_se_dictamina_segun_el_veredicto` |
| E3 | La corrida no toca RECHAZADO, RECIBIDO (previo sin XML), NO_CONCILIABLE ni CANCELADO | `backend/tests/test_maquina_estados.py::test_la_corrida_no_toca_lo_que_no_puede_conciliar` |
| E4 | EN_EXCEPCION → CONCILIADO al aceptar (MATCH, MANUAL, con responsable y bitácora) | `backend/tests/test_maquina_estados.py::test_resolver_aceptando_cierra_la_excepcion` |
| E5 | EN_EXCEPCION → EN_EXCEPCION al no aceptar: se respeta el veredicto del motor y sigue en la cola | `backend/tests/test_maquina_estados.py::test_resolver_sin_aceptar_deja_el_cfdi_en_la_cola` |
| E6 | INVÁLIDA: resolver un CFDI CONCILIADO (servicio: TransicionInvalida; API: 409 sin cambios ni bitácora) | `backend/tests/test_maquina_estados.py::test_resolver_un_cfdi_conciliado_es_transicion_invalida`, `backend/tests/test_maquina_estados.py::test_resolver_un_cfdi_conciliado_responde_409_sin_cambios_ni_auditoria` |
| E7 | INVÁLIDA: reabrir una excepción ya aceptada (409) | `backend/tests/test_maquina_estados.py::test_una_excepcion_ya_aceptada_no_se_reabre` |
| E8 | Re-conciliar reemplaza el veredicto (no duplica) y limpia la resolución manual «no aceptar» cuando llega la línea | `backend/tests/test_maquina_estados.py::test_reconciliar_cuando_llega_el_reporte_limpia_la_resolucion_manual` |
| E9 | Resolver una conciliación que no existe → 404 | `backend/tests/test_maquina_estados.py::test_resolver_una_conciliacion_inexistente_responde_404` |
| E10 | Baja: una persona con nombre y motivo (mínimo 5 caracteres) saca un par de CONCILIADO; su línea queda libre y el motor no lo re-concilia solo (BAJA_MANUAL); por la API sólo analista/administrador, 409 si no está CONCILIADO | `backend/tests/test_maquina_estados.py::test_la_baja_de_una_persona_libera_la_linea_y_el_motor_no_la_deshace`, `backend/tests/test_maquina_estados.py::test_la_baja_exige_un_motivo`, `backend/tests/test_maquina_estados.py::test_baja_por_la_api_queda_con_nombre_motivo_y_bitacora` |
| E11 | Cancelación ante el SAT: CANCELADO es terminal (no se vuelve a cancelar ni se resuelve) | `backend/tests/test_maquina_estados.py::test_un_cfdi_cancelado_no_se_vuelve_a_cancelar_ni_se_resuelve`, `backend/tests/test_invariantes.py::test_la_cancelacion_libera_la_linea_con_rastro_y_la_corrida_la_informa_sin_detenerse` |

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

El lote golden `backend/tests/golden/lote_2026_09/` (33 CFDIs sintéticos: variantes reales del CFDI 4.0, notas
de crédito E contra líneas negativas, P y T, una cancelación, empates, persona física con retención, receptor con
otro CP, IVA distinto y un PPD; el reporte de venta de cada periodo con su encabezado; el resultado esperado POR
CFDI y POR REGLA; y las cifras de control de cada corrida) lo escribe `generar_lote.py` desde un **guion declarado a mano** que se
contrasta con una segunda lectura de estas reglas escrita aparte (no usa `app.services`). La operación se
reproduce por la API: el analista carga los reportes, cada agencia sube sus XML, el analista corre la
conciliación de cada periodo, registra las cancelaciones ante el SAT, vuelve a correr y exporta el corte. Comparación por **multiconjunto** con llave UUID (nunca
posicional) + cifras control: conteo, sumas en `Decimal`, conteos por estado/resultado/regla y hash del lote.

Medición vigente (25-nov-2026, segunda vuelta): **coincide en 33 de 33 CFDIs**; por regla fiscal, 33 de 33 en cada
una de las 13; por regla de decisión: EXACTA 7/7, EN_TOLERANCIA 4/4, FUERA_DE_TOLERANCIA 4/4, EMPATE 3/3, SIN_REPORTE
3/3, IVA_DISTINTO 1/1, CANCELADO_SAT 1/1, TIPO_NO_CONCILIABLE 2/2 y los 8 rechazos con su regla; las corridas de los 4
periodos registran las cifras del oráculo y cuadran. Con la bandera de método de pago encendida cambia sólo lo que
el oráculo dice (el PPD: EXACTA coincide en 6 de 7).

| # | Regla | Pruebas |
|---|---|---|
| P1 | El golden corresponde a su guion byte a byte y sus cifras control cuadran con sus filas | `backend/tests/test_paridad_golden.py::test_el_golden_esta_al_dia_con_su_guion`, `backend/tests/test_paridad_golden.py::test_las_cifras_control_cuadran_con_las_filas_del_golden` |
| P2 | La salida del sistema para el lote es igual al golden (decisión y regla de cada CFDI, y cifras control) | `backend/tests/test_paridad_golden.py::test_paridad_del_lote_contra_el_golden` |
| P3 | El orden de carga NO cambia el resultado (tampoco el del par de duplicados, que va a EMPATE); el comparador no es posicional y cuenta duplicados | `backend/tests/test_paridad_golden.py::test_el_orden_de_carga_no_cambia_el_resultado`, `backend/tests/test_paridad_golden.py::test_el_comparador_es_por_multiconjunto_y_no_posicional`, `backend/tests/test_paridad_golden.py::test_el_comparador_normaliza_separador_de_miles_bom_y_mayusculas` |
| P4 | CONTROL NEGATIVO: un golden alterado produce exactamente las diferencias sembradas | `backend/tests/test_paridad_golden.py::test_control_negativo_un_golden_alterado_se_detecta` |
| P5 | CONTROL NEGATIVO: un reporte de venta alterado se detecta en esa fila, en su regla de decisión (3 de 4) y en las cifras control | `backend/tests/test_paridad_golden.py::test_control_negativo_un_reporte_de_venta_alterado_se_detecta` |
| P6 | El contrato OpenAPI versionado está al día y cada operación está documentada | `backend/tests/test_openapi.py::test_el_contrato_versionado_esta_al_dia`, `backend/tests/test_openapi.py::test_cada_operacion_esta_documentada` |
| P7 | La coincidencia es completa POR REGLA: cada una de las 13 reglas fiscales y cada regla de decisión | `backend/tests/test_paridad_golden.py::test_la_coincidencia_es_completa_en_cada_regla_fiscal_y_de_decision` |
| P8 | CONTROL NEGATIVO: un oráculo por regla alterado en UNA regla de UN CFDI se detecta sólo ahí (24 de 25) | `backend/tests/test_paridad_golden.py::test_control_negativo_un_oraculo_por_regla_alterado_se_detecta_en_esa_regla` |
| P9 | Cada corrida registra las cifras de control que calculó el oráculo, sin descuadres | `backend/tests/test_paridad_golden.py::test_cada_corrida_registra_las_cifras_de_control_del_oraculo` |
| P10 | El reporte que llega después de los CFDIs da el mismo resultado (la corrida concilia lo pendiente) | `backend/tests/test_paridad_golden.py::test_el_reporte_que_llega_despues_de_los_cfdis_da_el_mismo_resultado` |
| P11 | CONTROL NEGATIVO: un reporte del lote que no cuadra con su encabezado se rechaza completo | `backend/tests/test_paridad_golden.py::test_control_negativo_un_reporte_que_no_cuadra_se_rechaza_completo` |
| P12 | Reenviar el lote completo (CFDIs y reportes) no cambia nada ni duplica | `backend/tests/test_paridad_golden.py::test_reenviar_el_lote_completo_es_idempotente` |
| P13 | Con la bandera del método de pago encendida cambian exactamente las filas que dice el oráculo, y nada más | `backend/tests/test_paridad_golden.py::test_con_la_bandera_de_metodo_de_pago_solo_cambia_lo_que_el_oraculo_dice` |

## 11. Invariantes entre corridas

Lo que una sola corrida no ve: la SEGUNDA pasada (con reglas nuevas, un comprobante repetido, un reporte
recargado o los lotes en otro orden) no puede deshacer ni cambiar lo que la primera ya resolvió. Revisión de
conciliación del 25-nov: el par vigente se conserva si el CFDI aún puede amparar su línea; sólo una REGLA que lo
impide detiene la corrida; cancelación ante el SAT y baja de una persona son reducciones legítimas.

| # | Invariante | Pruebas |
|---|---|---|
| INV1 | Política «conservar el par vigente si el CFDI sigue pudiendo amparar»: un cambio de tolerancia no baja un CONCILIADO (antes la corrida se detenía) | `backend/tests/test_invariantes.py::test_con_tolerancia_mas_estricta_el_par_vigente_se_conserva` |
| INV2 | El motor no sobrescribe una aceptación manual: conserva método, responsable y nota (antes la regresaba a la cola y borraba quién la aceptó) | `backend/tests/test_invariantes.py::test_reconciliar_no_deshace_la_aceptacion_del_analista` |
| INV3 | Una línea no la amparan dos comprobantes (ni por orden de llegada ni por aceptación manual) | `backend/tests/test_invariantes.py::test_dos_cfdis_del_mismo_importe_nunca_se_concilian_ambos_contra_una_linea`, `backend/tests/test_invariantes.py::test_un_cfdi_tiene_a_lo_mas_una_conciliacion_en_la_base` |
| INV4 | Recargar el mismo CFDI no duplica nada (ver R1–R5) | `backend/tests/test_reenvio_idempotente.py::test_reenviar_el_mismo_cfdi_responde_409_y_no_cambia_nada`, `backend/tests/test_paridad_golden.py::test_reenviar_el_lote_completo_es_idempotente` |
| INV5 | Recargar el mismo reporte de venta (aunque cambie su referencia o el orden de sus líneas) devuelve la carga original y no duplica líneas ni cargas | `backend/tests/test_reportes_y_corridas.py::test_recargar_el_mismo_reporte_no_duplica_nada`, `backend/tests/test_reportes_y_corridas.py::test_reporte_y_corrida_por_la_api` |
| INV6 | Sólo una REGLA que impide amparar (p. ej. el veto por método de pago encendido sobre un PPD conciliado) DETIENE la corrida: no aplica nada, queda registrada con la lista y la API responde 409 | `backend/tests/test_invariantes.py::test_una_regla_que_impide_amparar_detiene_la_corrida_sin_soltar_resultados`, `backend/tests/test_reportes_y_corridas.py::test_una_regla_nueva_que_impide_amparar_detiene_la_corrida_y_no_suelta_resultados` |
| INV7 | Re-procesar el periodo sin cambios da las mismas cifras y no duplica conciliaciones; las aceptaciones manuales se conservan | `backend/tests/test_reportes_y_corridas.py::test_reprocesar_el_periodo_sin_cambios_da_las_mismas_cifras_y_no_duplica`, `backend/tests/test_reportes_y_corridas.py::test_la_corrida_conserva_las_aceptaciones_manuales` |
| INV8 | En la corrida, lo ya conciliado conserva su línea: un pendiente de menor id no se la quita | `backend/tests/test_reportes_y_corridas.py::test_el_que_ya_esta_conciliado_conserva_su_reporte_aunque_un_pendiente_anterior_tambien_cuadre` |
| INV9 | Reducciones LEGÍTIMAS: la cancelación ante el SAT (la línea vuelve a pendiente, con motivo y rastro) y la baja de una persona con nombre y motivo; la corrida las informa en `reducciones_legitimas` y no se detiene | `backend/tests/test_invariantes.py::test_la_cancelacion_libera_la_linea_con_rastro_y_la_corrida_la_informa_sin_detenerse`, `backend/tests/test_invariantes.py::test_la_linea_que_libera_una_cancelacion_la_toma_el_que_esperaba`, `backend/tests/test_invariantes.py::test_la_baja_de_una_persona_es_legitima_y_la_corrida_la_informa`, `backend/tests/test_reportes_y_corridas.py::test_reporte_y_corrida_por_la_api` |
| INV10 | Restaurar desde una corrida anterior (por id o por fecha) devuelve sus pares; lo cancelado después no se «des-cancela»; sin corrida anterior, 404 | `backend/tests/test_invariantes.py::test_restaurar_vuelve_a_los_pares_de_la_corrida_anterior_por_id_y_por_fecha`, `backend/tests/test_invariantes.py::test_restaurar_no_des_cancela_lo_cancelado_despues`, `backend/tests/test_invariantes.py::test_restaurar_por_la_api_sin_corrida_anterior_responde_404` |
| INV11 | El resultado NO depende del orden: las 120 permutaciones de los CFDIs contra las líneas en dos órdenes, con ids reasignados, dan el mismo reparto; y el lote golden en orden inverso, el mismo corte | `backend/tests/test_invariantes.py::test_el_resultado_no_depende_del_orden_de_los_lotes`, `backend/tests/test_paridad_golden.py::test_el_orden_de_carga_no_cambia_el_resultado` |
| INV12 | Un CFDI ampara un solo periodo y nunca uno anterior a su emisión | `backend/tests/test_invariantes.py::test_un_cfdi_ampara_un_solo_periodo_y_nunca_uno_anterior_a_su_emision`, `backend/tests/test_invariantes.py::test_un_cfdi_tiene_a_lo_mas_una_conciliacion_en_la_base` |
| INV13 | Ingesta idempotente por UUID: el original sustituye al registro previo en el mismo registro, conservando sus relaciones | `backend/tests/test_invariantes.py::test_el_original_sustituye_al_registro_previo_en_el_mismo_registro`, `backend/tests/test_invariantes.py::test_un_previo_cancelado_sigue_cancelado_cuando_llega_su_original` |
| INV14 | Caché: no hay cachés de resultados (la única es la configuración); cada corrida guarda las reglas con que se calculó su foto. Una caché nueva debe llevar la versión del código en su llave | `backend/tests/test_invariantes.py::test_no_hay_cache_de_resultados_sin_la_version_del_codigo_en_su_llave`, `backend/tests/test_invariantes.py::test_cada_corrida_guarda_las_reglas_con_que_se_calculo_su_foto` |

## 12. Reporte de venta, corrida por periodo y cifras de control · `backend/app/services/reportes.py`, `corridas.py`

El reporte de venta llega por periodo con su ENCABEZADO (total de comisión y número de líneas) y sus LÍNEAS
(una por agencia): `POST /api/reportes-venta`. La corrida (`POST /api/periodos/{periodo}/conciliar`) vuelve a
pasar el periodo por el motor y registra sus cifras de control en `corridas_conciliacion` (`GET /api/corridas`).
Las cifras son una función PURA del dominio (`cifras_de_control`); cada cuadre tiene un caso que lo rompe a
propósito.

| # | Regla | Pruebas |
|---|---|---|
| RV1 | Un reporte se guarda sólo si sus líneas suman el total declarado, llegan todas las declaradas, ninguna clave de línea se repite y el periodo es AAAA-MM-P1/P2; si no, se rechaza COMPLETO (422 con los descuadres) | `backend/tests/test_reportes_y_corridas.py::test_un_reporte_que_cuadra_se_guarda_con_su_encabezado`, `backend/tests/test_reportes_y_corridas.py::test_un_reporte_que_no_cuadra_se_rechaza_completo` |
| RV2 | Una línea cuya clave ya existe en el periodo (de otra carga) rechaza el reporte completo (409): corregir una línea no lo decide una carga | `backend/tests/test_reportes_y_corridas.py::test_un_reporte_que_contradice_lo_cargado_se_rechaza_sin_tocar_nada` |
| RV3 | Varios reportes complementarios del periodo suman; el periodo cuadra contra lo que declararon sus cargas | `backend/tests/test_reportes_y_corridas.py::test_dos_reportes_complementarios_del_periodo_cuadran_contra_lo_que_declararon` |
| RV4 | Cargar reportes y correr el periodo es sólo de analista y administrador; el periodo malformado es 422 | `backend/tests/test_reportes_y_corridas.py::test_reporte_y_corrida_por_la_api` |
| RV5 | Una agencia puede tener varias líneas en el periodo: su comisión, devoluciones o ajustes NEGATIVOS (los ampara una nota de crédito) y líneas en cero; cada una con su clave (o RFC#n) | `backend/tests/test_reportes_y_corridas.py::test_una_agencia_puede_tener_comision_devolucion_negativa_y_linea_en_cero` |
| CO1 | La corrida re-concilia lo que esperaba su reporte y registra cifras que cuadran (conteos e importes escritos a mano en la prueba) | `backend/tests/test_reportes_y_corridas.py::test_la_corrida_concilia_lo_que_esperaba_su_reporte_y_sus_cifras_cuadran` |
| CO2 | Un periodo sin comprobantes cuadra en cero (sin `IN ()` vacío) | `backend/tests/test_reportes_y_corridas.py::test_la_corrida_de_un_periodo_vacio_cuadra_en_cero` |

### Cifras de control por corrida

«Recibidos» se cuenta desde una fuente INDEPENDIENTE del estado (las validaciones: aprobó todo, es I o E, no está
cancelado ni es un previo). Los importes se cuentan en la MISMA base en los dos lados (lo comparado de cada CFDI
contra |comisión|) y con signo (la nota de crédito y su línea restan). Con K3 y K4 el importe conciliado cuadra
contra ambos lados: `importe conciliado (CFDI) − conciliado sin línea − Σ diferencias = importe conciliado
(reporte)`. Del lado del reporte: `líneas conciliadas + sin factura + en cero = líneas del periodo`.

| # | Cuadre | Pruebas |
|---|---|---|
| K0 | cargados = rechazados + no conciliables + cancelados + previos sin XML + recibidos; un periodo que cuadra da sus conteos e importes y ningún descuadre; el importe conciliado cuadra contra ambos lados en la misma base | `backend/tests/test_cifras_control.py::test_un_periodo_que_cuadra_da_sus_cifras_y_ningun_descuadre`, `backend/tests/test_cifras_control.py::test_el_importe_conciliado_cuadra_contra_ambos_lados_en_la_misma_base`, `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K1 | conciliados + excepciones + pendientes = recibidos (un CONCILIADO que reprobó su validación lo rompe) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K2 | Todo CFDI dictaminado tiene su conciliación | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K3 | CFDI por CFDI: monto comparado − diferencia registrada = \|comisión VIGENTE\| de su línea (detecta conciliaciones viejas tras corregir una línea) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K4 | Una línea la ampara a lo más un comprobante | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K5 | La línea es de la agencia, el periodo y el signo del CFDI (un I contra una línea negativa lo rompe) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K6 | Lado reporte: líneas conciliadas + sin factura + en cero = líneas del periodo, y sus importes suman lo reportado (una línea en cero «amparada» lo rompe) | `backend/tests/test_cifras_control.py::test_el_lado_reporte_cuadra_por_lineas_e_importes`, `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |
| K7 | Σ líneas del reporte del periodo = Σ totales declarados por sus cargas (líneas sin carga también es descuadre) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe`, `backend/tests/test_reportes_y_corridas.py::test_dos_reportes_complementarios_del_periodo_cuadran_contra_lo_que_declararon` |
| K8 | Cada CFDI recibido cuadra por dentro (conceptos = SubTotal; desglose = Total, las mismas funciones de V8/V17) | `backend/tests/test_cifras_control.py::test_cada_cuadre_detecta_el_caso_que_lo_rompe` |

## 13. Integración contra PostgreSQL real: concurrencia, traducciones del ORM y migraciones

SQLite serializa toda escritura y compara un ENUM como texto: lo que sigue sólo se prueba de verdad en
PostgreSQL (en el CI es obligatorio, `FM_EXIGIR_POSTGRES=1`). Las de concurrencia son deterministas: la primera
transacción retiene su candado; sin el `FOR UPDATE` la segunda cae en la trampa (se comprobó quitándolo).

| # | Regla | Pruebas |
|---|---|---|
| PG1 | Una cancelación simultánea a la corrida espera su candado (`FOR UPDATE` sobre el CFDI) y deja el rastro completo; sin él, el CFDI quedaba CANCELADO con su conciliación aún en EXACTA | `backend/tests/test_integracion_postgres.py::test_una_cancelacion_simultanea_a_la_corrida_deja_el_rastro_completo` |
| PG2 | Dos cargas simultáneas del mismo reporte dejan una sola carga y una sola línea (llave única de la huella) | `backend/tests/test_integracion_postgres.py::test_dos_cargas_simultaneas_del_mismo_reporte_dejan_una_sola_carga` |
| PG3 | Dos corridas simultáneas del periodo se serializan (`FOR UPDATE` sobre los CFDIs; sin él, la segunda reventaba con la llave única de `conciliaciones.cfdi_id`) | `backend/tests/test_integracion_postgres.py::test_dos_corridas_simultaneas_del_periodo_se_serializan` |
| PG4 | Un valor de ENUM mal escrito se rechaza con 422 antes de llegar a la base (en PostgreSQL sería un 500) | `backend/tests/test_integracion_postgres.py::test_un_valor_de_enum_mal_escrito_se_rechaza_antes_de_llegar_a_la_base` |
| PG5 | `IN ()` vacío: no se consulta | `backend/tests/test_integracion_postgres.py::test_un_in_vacio_no_consulta_y_no_falla`, `backend/tests/test_reportes_y_corridas.py::test_la_corrida_de_un_periodo_vacio_cuadra_en_cero` |
| PG6 | Las cifras de la corrida son enteros (un `sum()` de BIGINT en PostgreSQL es NUMERIC) | `backend/tests/test_integracion_postgres.py::test_las_cifras_de_la_corrida_salen_de_la_base_como_enteros` |
| PG7 | Ninguna consulta usa LIKE sin escapar (hoy no hay ninguna; si alguien agrega una, debe escapar «_» y «%») | `backend/tests/test_integracion_postgres.py::test_ninguna_consulta_usa_like_sin_escapar` |
| PG8 | De la primera versión a la última: el esquema del 19-nov + los bloques SQL del RUNBOOK tal cual + `create_all` = el esquema que crea el código desde cero, y los datos sobreviven | `backend/tests/test_esquema_postgres.py::test_el_runbook_trae_las_migraciones_en_orden`, `backend/tests/test_esquema_postgres.py::test_de_la_primera_version_a_la_ultima_por_las_migraciones_del_runbook` |
| PG9 | La API no arranca si a la base le falta una columna, tiene otro tipo o a un ENUM nativo le faltan valores (`create_all` no hace `ALTER TYPE ... ADD VALUE`) | `backend/tests/test_esquema_postgres.py::test_una_base_sin_su_migracion_se_detecta_antes_de_atender`, `backend/tests/test_esquema_postgres.py::test_un_enum_nativo_sin_sus_valores_nuevos_se_detecta`, `backend/tests/test_esquema_postgres.py::test_la_api_no_arranca_con_un_esquema_desactualizado` |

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
| CF5 | Las banderas (base de comparación, tasa de IVA, veto por método de pago) se leen de la configuración, APAGADAS o en su valor seguro por omisión, y un valor inválido es un problema | `backend/tests/test_base_y_banderas.py::test_las_banderas_se_leen_de_la_configuracion_y_se_validan` |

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
| `L05` | lectura | AGENCIA | Dictamen del comprobante | entrar como agencia → abrir el folio A-1003 | seed: P-PARCIAL-04, base del CFDI contra su línea (base contra base), desviación −$273.50 |
| `L06` | lectura | AGENCIA | Panel de conciliación | entrar como agencia → buscar el panel, la exportación y la bitácora | docs/reglas.md S5: la agencia no entra a la operación |
| `L07` | lectura | ANALISTA | Acceso | abrir el portal → clic en la pista «Analista» → Entrar | seed: usuario analista1 |
| `L08` | lectura | ANALISTA | Panel de conciliación | entrar como analista → leer las cuatro tarjetas | seed: 13 MATCH del motor + P-PARCIAL-05 aceptada a mano; 4 PARCIAL y 3 NO_MATCH en la cola |
| `L09` | lectura | ANALISTA | Cola de excepciones | entrar como analista → leer la cola | seed: P-PARCIAL-01..04 y N-NOMATCH-01..03 |
| `L10` | lectura | ANALISTA | Cola de excepciones | entrar como analista → buscar la excepción de ATP081124RB7 en 2026-06-P2 | seed: P-PARCIAL-01, base del CFDI contra su línea (base contra base), desviación +$125.00 |
| `L11` | lectura | ANALISTA | Resolver excepción | entrar como analista → Resolver en la primera fila → Aceptar deshabilitado sin nota → Cancelar | la nota es obligatoria (mínimo 5 caracteres) y cancelar no escribe |
| `L12` | lectura | ANALISTA | Panel de conciliación | entrar como analista → ↓ Exportar CSV | seed: 24 CFDIs; total facturado $185,380.19 |
| `L13` | lectura | ANALISTA | Bitácora | entrar como analista → pestaña Bitácora | seed: bitácora de ejemplo + el inicio de sesión del propio escenario |
| `L14` | lectura | ANALISTA | Acceso | entrar como analista → Salir → recargar | cerrar sesión borra el token: recargar no regresa al panel |
| `E01` | escritura | ANALISTA | Resolver excepción | entrar como analista → Resolver la excepción de ATP081124RB7 en 2026-06-P2 → escribir la nota → Aceptar | seed: P-PARCIAL-01 pasa a CONCILIADO por criterio humano |

## 16. La demo pública · `demo/`

La página corre una copia en JavaScript de `repartir` (`demo/motor.mjs`). Las pruebas la abren en un Chrome sin
ventana, con los encabezados con los que se publica, y la comparan con el motor de Python. En el CI Chrome es
obligatorio; en local, sin él, se saltan.

| # | Regla | Pruebas |
|---|---|---|
| D1 | La página decide lo mismo que el motor: en 3,000 casos al azar dan la misma regla, la misma línea, la misma diferencia y los mismos nombres en el motivo | `backend/tests/test_demo.py::test_la_pagina_decide_lo_mismo_que_el_motor` |
| D2 | En los 120 órdenes, Tally da una sola respuesta y el programa común, doce. «Revolver» no repite un orden hasta que ya salieron todos | `backend/tests/test_demo.py::test_en_los_120_ordenes_tally_da_una_sola_respuesta_y_el_programa_comun_doce`, `backend/tests/test_demo.py::test_revolver_no_repite_un_orden_hasta_que_ya_salieron_todos` |
| D3 | Lo que se ve (casillas, hilos y motivos) es lo que decidió el motor, en los dos idiomas; cada motivo posible sale al menos una vez | `backend/tests/test_demo.py::test_la_pagina_muestra_lo_que_decide_el_motor_y_por_que` |
| D4 | Un importe nuevo empieza la cuenta otra vez y detiene la prueba de los 120 órdenes, si estaba corriendo | `backend/tests/test_demo.py::test_un_importe_nuevo_empieza_la_cuenta_otra_vez`, `backend/tests/test_demo.py::test_probar_todos_se_detiene_si_cambias_un_importe_y_si_no_llega_al_final` |
| D5 | Cambiar de idioma no borra lo probado; los dos idiomas dicen lo mismo y uno inexistente no rompe la página | `backend/tests/test_demo.py::test_cambiar_de_idioma_no_borra_lo_probado`, `backend/tests/test_demo.py::test_todo_esta_en_los_dos_idiomas` |

«Concilia tus facturas» (`demo/facturas/`) no lleva copia: corre en el navegador los mismos archivos de `backend/app` que usa
el comando `app.carpeta`. Los junta `despliegue/motor_navegador.py`, que también baja el intérprete y compara su huella.

| # | Regla | Pruebas |
|---|---|---|
| D6 | El CSV que baja la página es idéntico al que escribe el comando con las mismas facturas | `backend/tests/test_facturas_navegador.py::test_la_pagina_contesta_lo_mismo_que_el_comando` |
| D7 | Las facturas no salen del equipo: ya cargado el motor, conciliar no hace ninguna petición | `backend/tests/test_facturas_navegador.py::test_ya_cargado_el_motor_la_pagina_no_pide_nada_mas` |
| D8 | Si falta algo o no se puede leer, la página dice qué y no concilia a medias; sus dos idiomas están completos | `backend/tests/test_facturas_navegador.py::test_lo_que_falta_o_esta_mal_se_dice_y_no_se_concilia`, `backend/tests/test_facturas_navegador.py::test_la_pagina_en_ingles_y_sus_textos_completos` |
| D9 | Un ZIP se abre dentro de su carpeta, sólo saca los XML y, si está roto, tiene contraseña o al abrirse es demasiado grande, se explica | `backend/tests/test_facturas_navegador.py::test_un_zip_se_abre_dentro_de_su_carpeta_y_solo_saca_los_xml`, `backend/tests/test_facturas_navegador.py::test_un_zip_que_no_sirve_se_explica`, `backend/tests/test_facturas_navegador.py::test_un_zip_que_al_abrirse_llena_la_memoria_no_se_abre` |
| D10 | Las opciones de la página son las del comando y viaja todo lo que el motor importa, nada más | `backend/tests/test_facturas_navegador.py::test_las_opciones_de_la_pagina_son_las_del_comando`, `backend/tests/test_facturas_navegador.py::test_viaja_todo_lo_que_importa_el_motor_y_nada_mas` |

## Lo que NO cubre esta tabla (y por qué)

- **Vigencia real del certificado (V12)** y **estatus de cancelación**: exigen consultar al SAT; la cancelación la
  registra el analista con su motivo (`POST /api/cfdis/{id}/cancelar`), el sistema no la consulta solo.
- **Dos CFDIs sin timbre**: la columna `uuid` es única y vacía para ambos, así que el segundo recibe 409 en vez
  del 422 de UUID_PRESENTE. Comportamiento conocido, sin prueba que lo fije a propósito.
- **Facturación por partes** (varios CFDIs que suman una línea): no es una regla que alguien haya dicho; hoy el
  segundo va a excepción (C9/C11) y lo decide el analista. Si llega, cambia C9, no los invariantes.
- **Tasa de IVA por región** (p. ej. la fronteriza): hay UNA tasa configurada (FM_TASA_IVA); un CFDI con otra tasa
  legítima cae en IVA_DISTINTO y lo resuelve el analista.
- **La matriz de validaciones del SAT** no se pudo consultar (su servidor rechazó la conexión); las variantes citan
  sólo lo verificado en `cfdv40.xsd`, `tdCFDI.xsd`, `implocal.xsd` y `catCFDI.xsd`. La regla PPD ↔ forma 99 es una
  regla de NEGOCIO detrás de bandera, no la validación del SAT.
