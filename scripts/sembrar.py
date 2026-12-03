#!/usr/bin/env python3
"""Siembra del tablero: Excel (export de Power BI en Drive + Excel raíz) -> un CSV por pestaña del Sheet.

- Normaliza mayúsculas, tildes y espacios (misma cosa escrita distinto = un solo valor).
- `- Convocado - No Asistió` NO se fusiona: se convierte en la columna `asistio`.
- Añade `tipo_beneficiario` (Institución / Grupo / Red de maestros / Microcentro).
- Estudiantes: todos los aportantes (Gobernación y otros aliados). Incluye nombre (autorizado explícitamente
  para publicarse en el tablero, con el resto de la información de cada estudiante).
- Estado de los estudiantes: si existe el Listado General (cohortes 2024 en adelante), su estado actualizado
  reemplaza al del Excel de Drive, y de paso aporta documento, teléfono, correo y datos del acudiente para
  esas cohortes (las anteriores a 2024 no están en ese listado y quedan esos campos vacíos).
- Falla si la normalización cambia filas o totales.
"""
import argparse
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

RAIZ = Path(__file__).resolve().parent.parent

# Cifras de la última verificación (informativas: si cambian los datos, se muestran como "difiere").
FOTO = {
    "mf_filas": 4187, "mf_valor": 3514416268,
    "uc_filas": 962, "uc_valor": 3260918938,
    "consolidado": 6082183577,
    "depto": 5188467255, "comite": 893716322,
    "beneficiados": 37668, "estudiantes": 2741,
}

CONVOCADO = re.compile(r"\s*-\s*convocado\s*-\s*no\s+asisti[oó]\s*$", re.I)


def limpiar(s):
    return re.sub(r"\s+", " ", str(s)).strip()


def plegar(s):
    s = unicodedata.normalize("NFKD", limpiar(s))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def separar_asistencia(actividad):
    act = limpiar(actividad)
    m = CONVOCADO.search(act)
    if m:
        return act[: m.start()].strip(), False
    if "convocado" in act.lower():
        raise ValueError(f"Actividad con 'convocado' que no sigue el patrón esperado: {act!r}")
    return act, True


class Canon:
    """Elige, por (ámbito, valor plegado), la variante más frecuente como nombre canónico."""

    def __init__(self, tipo):
        self.tipo = tipo
        self.cuentas = defaultdict(Counter)  # con peso: decide el nombre canónico
        self.reales = defaultdict(Counter)   # filas reales de datos: es lo que se reporta

    def ver(self, ambito, valor, peso=1):
        k = (ambito, plegar(valor))
        self.cuentas[k][limpiar(valor)] += peso
        if peso == 1:
            self.reales[k][limpiar(valor)] += 1

    def cerrar(self):
        self.mapa = {k: sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] for k, c in self.cuentas.items()}
        return self

    def __call__(self, ambito, valor):
        return self.mapa[(ambito, plegar(valor))]

    def alias(self):
        filas = []
        for (ambito, _), cnt in self.cuentas.items():  # noqa: B007
            if len(cnt) < 2:
                continue
            canon = self.mapa[(ambito, _)]
            for crudo in cnt:
                n = self.reales[(ambito, _)][crudo]
                if crudo != canon and n:
                    filas.append({"tipo": self.tipo, "ambito": ambito, "crudo": crudo, "normalizado": canon, "filas": n})
        return filas


def tipo_beneficiario(institucion):
    p = plegar(institucion)
    if p.startswith("grupo "):
        return "Grupo de instituciones"
    if p.startswith("red de maestros"):
        return "Red de maestros"
    if p.startswith("formacion docente") or p.startswith("microcentro"):
        return "Microcentro / formación docente"
    if p in ("egresados", "empresarios"):
        return p.capitalize()
    return "Institución"


def num(x, dec=2):
    if pd.isna(x):
        return ""
    x = round(float(x), dec)
    return str(int(x)) if x == int(x) else f"{x:.{dec}f}".rstrip("0").rstrip(".")


def texto(v):
    """Como limpiar(), pero sin convertir NaN en la palabra 'nan' ni un entero leído como float en '123.0'."""
    if pd.isna(v):
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return limpiar(v)


def leer(path, hoja, renombrar, esperadas=None):
    df = pd.read_excel(path, sheet_name=hoja)
    faltan = [c for c in renombrar if c not in df.columns]
    if faltan:
        raise SystemExit(f"[ERROR] {Path(path).name} / {hoja}: faltan columnas {faltan}. Hay: {list(df.columns)}")
    return df[list(renombrar)].rename(columns=renombrar)


# Nombres de 2026 que no existen tal cual en la base: "Proyectos Pedagógicos Productivos" agrupa Escuela y Café y
# Seguridad Alimentaria; las pruebas Saber TyT viven en la base bajo "Estrategia de permanencia".
MAPA_2026 = {
    "Proyectos Pedagógicos Productivos": ["Escuela y Café", "Seguridad Alimentaria"],
    "Estrategias de permanencia": ["Estrategia de permanencia"],
    "Pruebas Saber T y T": ["Estrategia de permanencia"],
}


def leer_df(df, path, renombrar):
    faltan = [c for c in renombrar if c not in df.columns]
    if faltan:
        raise SystemExit(f"[ERROR] {Path(path).name}: faltan columnas {faltan}. Hay: {list(df.columns)}")
    return df[list(renombrar)].rename(columns=renombrar)


def leer_base_rica(path, hoja, convenio, estado="Estado Actividad", grupo="Proyecto"):
    """Como leer(), pero para una 'Base Datos' que mezcla varios convenios (trae además Fecha/Sede/Convenio,
    que el export de Drive no tiene) y hay que filtrar a uno solo antes de quedarse con el esquema estándar."""
    renombrar = {"Año": "anio", "Municipio": "municipio", "Institucion": "institucion", estado: "estado", grupo: "proyecto" if grupo == "Proyecto" else "proceso", "Actividad": "actividad", "Cantidad": "cantidad", "Valor": "valor", "Aportante": "aportante"}
    df = pd.read_excel(path, sheet_name=hoja)
    faltan = [c for c in [*renombrar, "Convenio"] if c not in df.columns]
    if faltan:
        raise SystemExit(f"[ERROR] {Path(path).name} / {hoja}: faltan columnas {faltan}. Hay: {list(df.columns)}")
    df = df[df["Año"].notna() & (df["Convenio"].map(plegar) == plegar(convenio))]
    return df[list(renombrar)].rename(columns=renombrar).reset_index(drop=True)


def actualizar_estado(est, nombre_est, ruta):
    """Reemplaza `estado` con el del Listado General (solo cohortes que trae, hoy 2024 en adelante), y de paso
    aporta documento, teléfono, correo y datos del acudiente de esos estudiantes (autorizado para publicarse).

    Cruce por nombre plegado y misma cohorte. Primero exacto; luego, para lo que queda, parecido (>= 0.92, mismo
    municipio, candidato único) porque el mismo estudiante aparece a veces con tildes u orden de apellidos distinto.
    Devuelve un resumen (sin nombres) para el reporte."""
    cols_contacto = ["Documento", "Teléfono", "Correo", "Acudiente", "Tel. Acudiente"]
    lst = pd.read_excel(ruta, usecols=["Nombre Completo", "Municipio", "Cohorte", "Estado", *cols_contacto])
    lst["k"] = lst["Nombre Completo"].map(plegar)
    lst["muni"] = lst["Municipio"].map(plegar)
    lst["cohorte"] = pd.to_numeric(lst["Cohorte"], errors="coerce")
    lst = lst[lst["k"] != ""].copy()

    canon = {plegar(e): e for e in est["estado"].unique()}  # respeta la escritura ya usada ("Activo", "Graduado"…)

    def estado_canonico(e):
        p = plegar(e)
        if "riesgo" in p:  # decisión del equipo: "En riesgo" se cuenta como Activo
            p = "activo"
        return canon.get(p, limpiar(e).capitalize())

    viejo = pd.DataFrame({"k": nombre_est, "muni": est["municipio"].map(plegar), "cohorte": pd.to_numeric(est["anio_ingreso"], errors="coerce")})
    n_viejo = viejo["k"].value_counts()
    n_lista = lst["k"].value_counts()

    usados, cruces = set(), {}  # índice de est -> fila de la lista
    for i, r in lst.iterrows():
        if n_lista[r["k"]] != 1:
            continue
        cand = viejo.index[(viejo["k"] == r["k"]) & (viejo["cohorte"] == r["cohorte"])]
        if len(cand) == 1 and n_viejo[r["k"]] == 1:
            cruces[cand[0]] = i
            usados.add(i)
    exactos = len(cruces)

    libres = viejo[~viejo.index.isin(cruces)]
    difusos = 0
    for i, r in lst.iterrows():
        if i in usados:
            continue
        pool = libres[(libres["cohorte"] == r["cohorte"]) & (libres["muni"] == r["muni"]) & ~libres.index.isin(cruces)]
        if pool.empty:
            continue
        sc = sorted(((SequenceMatcher(None, " ".join(sorted(r["k"].split())), " ".join(sorted(k.split()))).ratio(), j) for j, k in pool["k"].items()), reverse=True)
        if sc[0][0] >= 0.92 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 0.05):
            cruces[sc[0][1]] = i
            usados.add(i)
            difusos += 1

    for col_csv in ("documento", "telefono", "correo", "acudiente", "tel_acudiente"):
        if col_csv not in est.columns:
            est[col_csv] = ""
    cambios = Counter()
    for j, i in cruces.items():
        nuevo = estado_canonico(lst.at[i, "Estado"])
        if plegar(est.at[j, "estado"]) != plegar(nuevo):
            cambios[(est.at[j, "estado"], nuevo)] += 1
            est.at[j, "estado"] = nuevo
        # Sin puntos: alguna cédula viene escrita "1.058.526.531" en el Listado, y Sheets la vuelve a convertir
        # en número al subirla (interpretando los puntos como separador de miles), perdiendo el formato.
        est.at[j, "documento"] = texto(lst.at[i, "Documento"]).replace(".", "")
        est.at[j, "telefono"] = texto(lst.at[i, "Teléfono"])
        est.at[j, "correo"] = texto(lst.at[i, "Correo"])
        est.at[j, "acudiente"] = limpiar(lst.at[i, "Acudiente"]) if pd.notna(lst.at[i, "Acudiente"]) else ""
        est.at[j, "tel_acudiente"] = texto(lst.at[i, "Tel. Acudiente"])
    return {
        "lista": len(lst), "exactos": exactos, "difusos": difusos, "sin_cruce": len(lst) - len(usados),
        "cambios": cambios, "cohortes": sorted(int(c) for c in lst["cohorte"].dropna().unique()),
        "nombres": set(lst["k"]),
    }


def plegar_saber11(s):
    """Como plegar(), pero quitando 'Institución Educativa'/'Instituto'/'I.E.' y '- Sede Única': en el
    archivo de Saber 11 esas palabras varían de una institución a otra y no están en nuestros propios datos."""
    p = plegar(s)
    p = re.sub(r"^instituci[o0]n\s+educativa\s+|^instituto\s+|^i\.?\s*e\.?\s+", "", p)
    p = re.sub(r"\s*-?\s*sede\s+(unica|principal)\s*$", "", p)
    return p.strip()


def leer_saber11(ruta, mf, uc, ben):
    """Cruza el archivo de Saber 11 (dos hojas: puntajes e hitos de clasificación, unidas por código DANE) con
    SOLO las instituciones que aparecen en nuestros propios datos (mf/uc/beneficiados): es la decisión explícita
    del equipo de no publicar aquí instituciones que no acompañamos, aunque estén en el archivo de origen.

    El cruce es por (municipio, institución) ya plegados, con una segunda pasada por contención de texto (una
    cadena dentro de la otra) para los nombres que difieren por sufijos como "- Sede Principal" repetidos. Lo que
    no cruza se reporta (sin ser un error: es información de fuera de nuestro alcance, no un dato mal escrito)."""
    candidatos = {}  # municipio plegado -> {institución plegada -> nombre tal como lo usamos nosotros}
    for df in (mf, uc, ben):
        for m, i in zip(df["municipio"], df["institucion"]):
            candidatos.setdefault(plegar(m), {})[plegar_saber11(i)] = i

    def emparejar(muni_plegado, institucion_cruda):
        ip = plegar_saber11(institucion_cruda)
        cand = candidatos.get(muni_plegado, {})
        if ip in cand:
            return cand[ip]
        for clave, nombre in cand.items():
            if len(clave) >= 4 and (clave in ip or ip in clave):
                return nombre
        return None

    # Las columnas de puntaje no tienen nombre único en el Excel (están fusionadas en el encabezado): se leen por posición.
    crudo = pd.read_excel(ruta, sheet_name="IE Urbana -Rural", header=None, skiprows=2)
    crudo.columns = ["dane", "municipio", "institucion", "tipo", "naturaleza", "pg_2023", "pg_2024", "pg_2025", "lc_2023", "lc_2024", "lc_2025", "ma_2023", "ma_2024", "ma_2025", "sc_2023", "sc_2024", "sc_2025", "cn_2023", "cn_2024", "cn_2025", "in_2023", "in_2024", "in_2025"]
    clasif = pd.read_excel(ruta, sheet_name="Clasificación IE Urbana-Rural", header=None, skiprows=6)
    clasif.columns = ["municipio", "dane", "institucion", "tipo", "sector", "clasif_2023", "clasif_2024", "clasif_2025"]
    # Esta hoja repite cada institución como "Establecimiento" y como "Sede" (misma DANE, a veces con otra
    # clasificación): se usa solo la fila "Establecimiento", que es la que coincide 1 a 1 con la hoja de puntajes.
    clasif = clasif[clasif["tipo"] == "Establecimiento"][["dane", "clasif_2023", "clasif_2024", "clasif_2025"]]

    crudo = crudo.merge(clasif, on="dane", how="left", validate="one_to_one")

    filas = []
    excluidas = []
    for _, r in crudo.iterrows():
        mp = plegar(r["municipio"])
        nombre = emparejar(mp, r["institucion"])
        if nombre is None:
            excluidas.append((limpiar(r["municipio"]), limpiar(r["institucion"])))
            continue
        municipio_final = next((m for df in (mf, uc, ben) for m in df["municipio"] if plegar(m) == mp), limpiar(r["municipio"]).title())
        for anio in (2023, 2024, 2025):
            fila = {
                "dane": str(int(r["dane"])), "municipio": municipio_final, "institucion": nombre, "anio": anio,
                "puntaje_global": r[f"pg_{anio}"], "lectura_critica": r[f"lc_{anio}"], "matematicas": r[f"ma_{anio}"],
                "sociales_ciudadanas": r[f"sc_{anio}"], "ciencias_naturales": r[f"cn_{anio}"], "ingles": r[f"in_{anio}"],
                "clasificacion": r[f"clasif_{anio}"],
            }
            if pd.isna(fila["puntaje_global"]) and pd.isna(fila["clasificacion"]):
                continue  # ese año no se presentó: ni puntaje ni clasificación (p. ej. un colegio nuevo)
            filas.append(fila)

    out = pd.DataFrame(filas, columns=["dane", "municipio", "institucion", "anio", "puntaje_global", "lectura_critica", "matematicas", "sociales_ciudadanas", "ciencias_naturales", "ingles", "clasificacion"])
    for c in ("puntaje_global", "lectura_critica", "matematicas", "sociales_ciudadanas", "ciencias_naturales", "ingles"):
        out[c] = out[c].map(lambda x: num(x, 0))
    out["clasificacion"] = out["clasificacion"].map(lambda x: limpiar(x) if pd.notna(x) and plegar(x) != "no hay reporte" else "")
    return out, len(crudo), excluidas


def leer_metas(path, n_cols, nombres):
    df = pd.read_excel(path, sheet_name="Gobernación").iloc[:, :n_cols]
    df.columns = nombres
    df = df[df["actividad"].notna()].copy()
    df["actividad"] = df["actividad"].map(limpiar)
    # Una fórmula rota exportada desde Google Sheets llega como el texto "#ERROR!": se deja en blanco y se avisa
    # (no se inventa un valor; esa hoja no se sube sin revisarla).
    for c in nombres:
        if c in ("proyecto", "proceso", "actividad"):
            continue
        rotas = df[c].map(lambda v: isinstance(v, str))
        if rotas.any():
            print(f"[AVISO] {Path(path).name}/Gobernación: {int(rotas.sum())} celda(s) de '{c}' con texto en vez de número ({set(df.loc[rotas, c])}); quedan en blanco.")
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def leer_metas_2026(path):
    """Metas y avance 2026 de "Convenios y metas.xlsx" (hojas "Modelos 2026" y "U Campo 2026"), ya en totales
    (columnas TOTAL EJECUTADO y PENDIENTE; no se suman los informes 1, 2 y 3). Verifica que las filas sumen
    el total del convenio ($1.000.000.000) y el total ejecutado de la propia hoja."""
    salida = {}
    for hoja, grupo, extra in (("Modelos 2026", "proyecto", []), ("U Campo 2026", "proceso", ["reinversion", "departamento", "comite"])):
        d = pd.read_excel(path, sheet_name=hoja, header=None, skiprows=2)
        total = d.iloc[-1]
        d = d[d[1].notna()].reset_index(drop=True)
        n = lambda i: pd.to_numeric(d[i], errors="coerce")
        meta, faltante = n(2), n(17)
        faltante = faltante.fillna(meta - n(14)).clip(lower=0)  # "Acompañamiento integral" viene sin pendiente
        df = pd.DataFrame({
            "vigencia": 2026, grupo: d[0].map(limpiar), "actividad": d[1].map(limpiar),
            "valor_unitario": n(3), "meta": meta, "valor_meta": n(4),
            "ejecutado": n(14), "valor_ejecutado": n(15).fillna(0),
            "faltante": faltante, "valor_faltante": n(18).fillna(n(4) - n(15).fillna(0)), "adicional": 0,
        })
        if extra:
            df["reinversion"] = 0
            df["departamento"] = n(5)
            df["comite"] = n(6).fillna(0)
        if round(df["valor_meta"].sum()) != 1_000_000_000 or round(df["valor_ejecutado"].sum()) != round(float(total[15])):
            raise SystemExit(f"[ERROR] {hoja}: las filas no suman el total del convenio ni el total ejecutado de la hoja")
        salida[hoja] = df
    return salida["Modelos 2026"], salida["U Campo 2026"]


def avance_uc_2026(metas, uc):
    """El avance 2026 de Universidad en el Campo se calcula desde la base (convenio), que cuadra con el informe 3 y
    va por delante de "Convenios y metas.xlsx". De ese Excel quedan las metas y los aportes."""
    base = uc[(uc["anio"] == 2026) & (uc["estado"].map(plegar) != "adicional al convenio")]
    claves = {plegar(a): a for a in metas["actividad"]}
    nuevos = next(a for a in metas["actividad"] if "estudiantes nuevos" in plegar(a))
    articulacion = next(a for a in metas["actividad"] if "articulacion" in plegar(a))
    modulos = "Módulos de Educación Media (recursos reasignados)"

    def destino(actividad):
        k = plegar(actividad)
        if k.startswith("modulos") and k.endswith("educacion media"):
            return modulos
        if "acompanamiento y asesoria a estudiantes nuevos" in k:
            return nuevos
        if k.startswith("encuentro de docentes lideres"):
            return articulacion
        k = k.removesuffix(" - en custodia")
        if k not in claves:
            raise SystemExit(f"[ERROR] Avance UC 2026: actividad de la base sin meta: {actividad!r}")
        return claves[k]

    base = base.assign(destino=base["actividad"].map(destino))
    total = base.groupby("destino")[["cantidad", "valor"]].sum()
    metas = metas.copy()
    if modulos in total.index:  # no tenía meta propia: se hizo con recursos reasignados
        fila = {c: 0 for c in metas.columns} | {"vigencia": 2026, "proceso": "Dotación", "actividad": modulos, "meta": 1}
        pos = metas.index[metas["proceso"].map(plegar) == "dotacion"].max()
        metas = pd.concat([metas.loc[:pos], pd.DataFrame([fila]), metas.loc[pos + 1:]], ignore_index=True)
    for i, r in metas.iterrows():
        a = r["actividad"]
        cant, valor = (total.at[a, "cantidad"], total.at[a, "valor"]) if a in total.index else (0, 0)
        if a == nuevos:  # son tres acompañamientos a las mismas personas: el informe toma el promedio
            cant /= base.loc[base["destino"] == a, "actividad"].nunique()
        if a == modulos or r["meta"] == 1:  # actividad global: hecha o no hecha
            cant = 1 if valor else 0
        cant, valor = round(float(cant), 2), round(float(valor))
        falta = max(0.0, r["meta"] - cant)
        metas.loc[i, ["ejecutado", "valor_ejecutado", "faltante", "valor_faltante"]] = [cant, valor, falta, max(0, round(r["valor_meta"] - valor)) if falta else 0]
    if abs(metas["valor_ejecutado"].sum() - base["valor"].sum()) > 2:
        raise SystemExit("[ERROR] Avance UC 2026: las metas no suman lo mismo que la base")
    return metas


def metas_mf_2024():
    """Metas 2024 de Modelos Flexibles, del informe financiero 'Capítulo II' que pasó el equipo (no hay Excel
    fuente para esta vigencia, solo esa captura). "Faltante" viene directo del informe (columna "Pendiente");
    de ahí se derivan valor_meta/valor_faltante/ejecutado/valor_ejecutado, todos cruzados entre sí y contra los
    subtotales y el total general del informe ($1.000.010.048) antes de darlos por buenos."""
    # proyecto, actividad, valor_unitario, meta (cant.), faltante (pendiente)
    filas = [
        ("Escuela Nueva - Posprimaria", "Actividad de Acompañamiento a Instituciones Educativas: Sedes Principales y Sedes primera", 850546, 180, 52),
        ("Escuela Nueva - Posprimaria", "Acompañamiento a Microcentros Rurales", 765493, 50, 13),
        ("Escuela Nueva - Posprimaria", "Acompañamiento Redes de Maestros de Escuela Nueva", 765493, 26, 3),
        ("Escuela Nueva - Posprimaria", "Encuentro de Rectores de manera presencial", 288380, 89, 0),
        ("Escuela Nueva - Posprimaria", "Encuentro presidente de RED", 280000, 30, 0),
        ("Escuela Nueva - Posprimaria", "Capacitación de inducción a Docentes en Escuela Nueva", 659034, 300, 0),
        ("Escuela Nueva - Posprimaria", "Dotación material guías de interaprendizaje básica primaria - posprimaria", 442800, 100, 100),
        ("Educación Media", "Actividad de Acompañamiento a Instituciones Educativas", 850546, 60, 14),
        ("Educación Media", "Dotación Módulos Educación Media 10° y 11°", 2700000, 20, 20),
        ("Escuela y Café - Seguridad Alimentaria", "Actividad de Acompañamiento a diferentes sedes educativas", 850546, 50, 0),
        ("Escuela y Café", "Dotación Nueva Versión de Módulos Escuela y Café, Grados 4° a 11°", 946406, 20, 20),
        ("Seguridad Alimentaria", "Dotación Módulos Escuela y Seguridad Alimentaria, Grados 4° a 9°", 666809, 20, 20),
        ("Escuela y Café - Seguridad Alimentaria", "Dotación Libro de Proyectos Supervisados", 54010, 1999, 1999),
        ("Escuela y Café", "Capacitación de Docentes (inducción fortalecimiento)", 329519, 30, 30),
        ("Seguridad Alimentaria", "Capacitación de Docentes", 329519, 30, 30),
        ("Escuela Virtual", "Actividad de Acompañamiento", 850546, 80, 15),
        ("Escuela Virtual", "Capacitación docentes a I.E. en fase 1", 329519, 10, 0),
        ("Escuela Virtual", "Capacitación a I.E. a gerentes de telecentros", 329519, 34, 17),
        ("Escuela Virtual", "Dotación módulos de Escuela Virtual, Primaria, Posprimaria y Media", 971846, 99, 99),
        ("Escuela Virtual", "Capacitación de docentes para uso del kit de robótica", 329519, 80, 0),
    ]
    df = pd.DataFrame(filas, columns=["proyecto", "actividad", "valor_unitario", "meta", "faltante"])
    df["valor_meta"] = df["valor_unitario"] * df["meta"]
    df["valor_faltante"] = df["valor_unitario"] * df["faltante"]
    df["ejecutado"] = df["meta"] - df["faltante"]
    df["valor_ejecutado"] = df["valor_meta"] - df["valor_faltante"]
    df["adicional"] = 0
    total = int(df["valor_meta"].sum())
    if total != 1000010048:
        raise SystemExit(f"[ERROR] metas_mf_2024: el total da {total:,}, se esperaban $1.000.010.048. ¿Se corrigió alguna fila a medias?")
    return df[["proyecto", "actividad", "valor_unitario", "meta", "valor_meta", "ejecutado", "valor_ejecutado", "faltante", "valor_faltante", "adicional"]]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    docs = RAIZ / "docs"
    ap.add_argument("--mf-drive", type=Path, default=docs / "origen-drive" / "Modelos Flexibles - Gobernación.xlsx")
    ap.add_argument("--uc-drive", type=Path, default=docs / "origen-drive" / "U Campo - Gobernación.xlsx")
    ap.add_argument("--mf-raiz", type=Path, default=docs / "Informe Modelos Flexibles.xlsx")
    ap.add_argument("--uc-raiz", type=Path, default=docs / "Informe U Campo.xlsx")
    ap.add_argument("--tecnicos", type=Path, default=docs / "Activos Técnicos-Tecnólogos 2020-2024 - Formulado.xlsx", help="Base de técnicos profesionales (se usa solo la hoja 1, 'Activos Técnico 2020-2024').")
    ap.add_argument("--estado-tecnicos", type=Path, default=docs / "estado técnicos" / "Listado_General_Estudiantes.xlsx", help="Listado General con el estado actualizado de los estudiantes (cohortes 2024 en adelante). Opcional.")
    ap.add_argument("--saber11", type=Path, default=docs / "Saber 11" / "Rural- Urbana Rural- Pruebas Saber 11..xlsx", help="Puntajes y clasificación de Saber 11 por institución, 2023-2025. Opcional.")
    ap.add_argument("--metas-2026", type=Path, default=docs / "Convenios y metas.xlsx", help="Metas y avance 2026 del convenio, en totales.")
    ap.add_argument("--vigencia-metas-mf", type=int, default=2025, help="Vigencia de las metas de Modelos Flexibles (confirmada con el equipo: informe financiero 2025).")
    ap.add_argument("--vigencia-metas-uc", type=int, default=2024, help="Vigencia de las metas de Universidad en el Campo (su ciclo de 'Etapas' no coincide con el de Modelos Flexibles).")
    ap.add_argument("--out", type=Path, default=RAIZ / "datos" / "sheet")
    a = ap.parse_args()

    log = []

    def p(*t):
        linea = " ".join(str(x) for x in t)
        log.append(linea)
        print(linea)

    # ---------- lectura ----------
    # La "Base Datos" del Excel raíz es más completa y más reciente que el export de Drive (trae Fecha/Sede/
    # Convenio, que de momento no se usan, y mezcla Manizales con Gobernación): se filtra a Gobernación.
    mf = leer_base_rica(a.mf_raiz, "Base Datos", "Gobernación")
    uc = leer_base_rica(a.uc_raiz, "Base Datos", "Gobernación", estado="Estado Convenio", grupo="Proceso")
    ben = leer(a.mf_raiz, "Beneficiados", {"Año": "anio", "Municipio": "municipio", "Institucion": "institucion", "Sede": "sede", "Beneficiados": "beneficiados"})
    # Cada sede aparece una sola vez por año: el Excel trae filas repetidas (a veces con un valor distinto; gana el más repetido).
    ben["_k"] = list(zip(ben["anio"], ben["municipio"].map(plegar), ben["institucion"].map(plegar), ben["sede"].map(plegar)))
    n_ben_crudo = len(ben)
    ben["beneficiados"] = ben.groupby("_k")["beneficiados"].transform(lambda x: x.mode().iloc[0])
    ben = ben.drop_duplicates("_k").drop(columns="_k").reset_index(drop=True)
    print(f"[beneficiados] {n_ben_crudo - len(ben)} filas repetidas quitadas ({n_ben_crudo} -> {len(ben)})")
    # Técnicos profesionales: hoja 1 ("Activos Técnico 2020-2024") de la base de activos; solo esa hoja.
    est_todo = pd.read_excel(a.tecnicos, sheet_name=0)
    est_todo.columns = [limpiar(c) for c in est_todo.columns]
    est = leer_df(est_todo, a.tecnicos, {"Año": "anio_ingreso", "Municipio": "municipio", "Institución Educativa": "institucion", "Universidad": "universidad", "Programa": "programa", "Género": "genero", "Estado": "estado", "Financiador": "financiador", "Año Graduación": "anio_graduacion"})
    # El tablero muestra las cohortes desde 2022 (las de 2020-2021 de la base no se publican).
    est_todo = est_todo[est["anio_ingreso"] >= 2022].reset_index(drop=True)
    est = est[est["anio_ingreso"] >= 2022].reset_index(drop=True)
    est["nombre"] = est_todo["Nombres y Apellidos"].map(lambda x: limpiar(x) if pd.notna(x) else "")
    est["documento"] = est_todo["Documento"].map(lambda x: texto(x).replace(".", ""))
    est["telefono"] = est_todo["Teléfono"].map(texto)
    est["financiador"] = est["financiador"].map(lambda x: limpiar(x) if pd.notna(x) else "Sin dato")
    _fin = {}
    for v in est["financiador"]:  # "COLLECTIVE" y "Collective" son el mismo aportante
        _fin.setdefault(plegar(v), Counter())[v] += 1
    est["financiador"] = est["financiador"].map(lambda v: _fin[plegar(v)].most_common(1)[0][0])
    est["anio_graduacion"] = pd.to_numeric(est["anio_graduacion"], errors="coerce").astype("Int64")
    # Nombre plegado de cada estudiante, alineado con `est` (mismo índice): para cruzar con el Listado General.
    nombre_est = est_todo["Nombres y Apellidos"].map(lambda x: plegar(x) if pd.notna(x) else "")

    metas_mf = leer_metas(a.mf_raiz, 10, ["proyecto", "actividad", "valor_unitario", "meta", "valor_meta", "ejecutado", "valor_ejecutado", "faltante", "valor_faltante", "adicional"])
    metas_uc = leer_metas(a.uc_raiz, 13, ["proceso", "actividad", "valor_unitario", "meta", "valor_meta", "ejecutado", "valor_ejecutado", "faltante", "valor_faltante", "adicional", "reinversion", "departamento", "comite"])

    # Confirmado con el equipo (informe financiero 2025, "Capítulo II"): estas 3 actividades ya cerraron al
    # 100%, aunque la hoja "Gobernación" del Excel todavía trae la ejecución parcial de un corte anterior.
    CUMPLIDAS_100_MF = {
        ("Escuela Nueva - Posprimaria", "Dotación de baterias evaluativas"),
        ("Escuela y Café - Seguridad Alimentaria", "Visita de asesoría y acompañamiento"),
        ("Escuela Virtual", "Visita de asesoría y acompañamiento"),
    }
    cerradas = 0
    for i, r in metas_mf.iterrows():
        if (r["proyecto"], r["actividad"]) in CUMPLIDAS_100_MF:
            metas_mf.loc[i, ["ejecutado", "valor_ejecutado", "faltante", "valor_faltante"]] = [r["meta"], r["valor_meta"], 0, 0]
            cerradas += 1
    if cerradas != len(CUMPLIDAS_100_MF):
        raise SystemExit(f"[ERROR] Se esperaban {len(CUMPLIDAS_100_MF)} actividades para cerrar al 100%, se encontraron {cerradas}. ¿Cambió el nombre de alguna?")

    # Las metas 2024 de Modelos Flexibles no están en ningún Excel: se agregan aparte (ver metas_mf_2024) y
    # quedan con su propia vigencia, junto a las de vigencia_metas_mf (confirmadas como 2025).
    metas_mf.insert(0, "vigencia", a.vigencia_metas_mf)
    metas_mf_24 = metas_mf_2024()
    metas_mf_24.insert(0, "vigencia", 2024)
    metas_mf = pd.concat([metas_mf, metas_mf_24], ignore_index=True)
    metas_mf_26, metas_uc_26 = leer_metas_2026(a.metas_2026)
    metas_mf = pd.concat([metas_mf, metas_mf_26], ignore_index=True)

    # El export de Power BI multiplica por 1e8 algunas cantidades decimales (0,97149831 -> 97149831).
    # Ninguna cantidad real pasa de 50, así que todo valor >= 1e6 es ese artefacto y se repara con certeza.
    reparadas = []
    for nombre, df in (("Modelos Flexibles", mf), ("Universidad en el Campo", uc)):
        df["cantidad"] = df["cantidad"].astype(float)
        malas = df["cantidad"] >= 1e6
        if malas.any():
            reparadas.append((nombre, int(malas.sum()), [round(float(x), 8) for x in (df.loc[malas, "cantidad"] / 1e8)][:3]))
            df.loc[malas, "cantidad"] = df.loc[malas, "cantidad"] / 1e8
        if df["cantidad"].max() > 1000:
            raise SystemExit(f"[ERROR] {nombre}: quedan cantidades > 1000 tras la reparación (máx {df['cantidad'].max():,.0f}). Revisar el export.")

    src = {
        "mf_filas": len(mf), "mf_valor": mf["valor"].sum(), "mf_cant": mf["cantidad"].sum(),
        "uc_filas": len(uc), "uc_valor": uc["valor"].sum(), "uc_cant": uc["cantidad"].sum(),
        "ben_filas": len(ben), "ben_total": ben["beneficiados"].sum(), "est_filas": len(est),
    }

    # ---------- asistencia (antes de plegar nombres de actividad) ----------
    for df in (mf, uc):
        par = df["actividad"].map(separar_asistencia)
        df["actividad"] = par.map(lambda t: t[0])
        df["asistio"] = par.map(lambda t: t[1])

    # ---------- canónicos ----------
    c_muni, c_inst, c_act, c_estado = Canon("municipio"), Canon("institucion"), Canon("actividad"), Canon("estado")
    c_otros = {k: Canon(k) for k in ("proyecto", "proceso", "aportante", "universidad", "programa", "sede")}
    for df in (mf, uc, ben, est):
        for m in df["municipio"]:
            c_muni.ver("", m)
    c_muni.cerrar()
    for df in (mf, uc, ben, est):
        df["municipio"] = df["municipio"].map(lambda v: c_muni("", v))
        for m, i in zip(df["municipio"], df["institucion"]):
            c_inst.ver(m, i)
    c_inst.cerrar()
    for df in (mf, uc, ben, est):
        df["institucion"] = [c_inst(m, i) for m, i in zip(df["municipio"], df["institucion"])]

    saber11 = saber11_total = saber11_excluidas = None
    if a.saber11.exists():
        saber11, saber11_total, saber11_excluidas = leer_saber11(a.saber11, mf, uc, ben)

    for df in (mf, uc):
        for v in df["actividad"]:
            c_act.ver("", v)
        for v in df["estado"]:
            c_estado.ver("", v)
    for df in (metas_mf, metas_uc):
        for v in df["actividad"]:
            c_act.ver("", v, peso=1000)  # el nombre "oficial" de las metas gana el desempate
    c_act.cerrar(); c_estado.cerrar()
    for df in (mf, uc):
        df["actividad"] = df["actividad"].map(lambda v: c_act("", v))
        df["estado"] = df["estado"].map(lambda v: c_estado("", v))
    for df in (metas_mf, metas_uc):
        df["actividad"] = df["actividad"].map(lambda v: c_act("", v))

    for col, df in (("proyecto", mf), ("proceso", uc), ("aportante", mf), ("aportante", uc), ("universidad", est), ("programa", est), ("sede", ben)):
        for v in df[col]:
            c_otros[col].ver("", v)
    for c in c_otros.values():
        c.cerrar()
    for col, df in (("proyecto", mf), ("proceso", uc), ("aportante", mf), ("aportante", uc), ("universidad", est), ("programa", est), ("sede", ben)):
        df[col] = df[col].map(lambda v: c_otros[col]("", v))
    for df in (mf, uc, est):
        df["estado"] = df["estado"].map(limpiar)
    est["genero"] = est["genero"].map(texto)
    est["financiador"] = est["financiador"].map(limpiar)

    cruce = None
    if a.estado_tecnicos.exists():
        cruce = actualizar_estado(est, nombre_est, a.estado_tecnicos)
    for col_csv in ("documento", "telefono", "correo", "acudiente", "tel_acudiente"):
        if col_csv not in est.columns:
            est[col_csv] = ""

    # Decisión del equipo: quien sigue Activo habiendo ingresado en 2024 o antes está pendiente de grado.
    ESTADO_PENDIENTE = next((e for e in est["estado"].unique() if plegar(e) == "pendiente de grado"), "Pendiente de grado")
    a_pendiente = (est["estado"].map(plegar) == "activo") & (pd.to_numeric(est["anio_ingreso"], errors="coerce") <= 2024)
    n_a_pendiente = int(a_pendiente.sum())
    est.loc[a_pendiente, "estado"] = ESTADO_PENDIENTE

    for df in (mf, uc):
        df["tipo_beneficiario"] = df["institucion"].map(tipo_beneficiario)

    # ---------- mapa de proyectos (metas <-> base) ----------
    base_mf = {plegar(x): x for x in mf["proyecto"].unique()}
    base_uc = {plegar(x): x for x in uc["proceso"].unique()}
    mapa = []
    sin_mapa = []
    for prog, nombres_meta, base in (("Modelos Flexibles", metas_mf["proyecto"].unique(), base_mf), ("Universidad en el Campo", metas_uc["proceso"].unique(), base_uc)):
        for nm in nombres_meta:
            for parte in [limpiar(x) for x in str(nm).split(" - ")] if nm not in MAPA_2026 else MAPA_2026[nm]:
                if plegar(parte) in base:
                    mapa.append({"programa": prog, "nombre_meta": limpiar(nm), "nombre_base": base[plegar(parte)]})
                else:
                    sin_mapa.append((prog, nm, parte))
    metas_mf["proyecto"] = metas_mf["proyecto"].map(limpiar)
    metas_uc["proceso"] = metas_uc["proceso"].map(limpiar)
    metas_uc.insert(0, "vigencia", a.vigencia_metas_uc)
    metas_uc = pd.concat([metas_uc, avance_uc_2026(metas_uc_26, uc)], ignore_index=True)

    # ---------- salidas ----------
    def fmt(df, dec_cols):
        out = df.copy()
        for c, d in dec_cols.items():
            out[c] = out[c].map(lambda x, d=d: num(x, d))
        return out

    if "asistio" in mf:
        for df in (mf, uc):
            df["asistio"] = df["asistio"].map(lambda b: "TRUE" if b else "FALSE")
    est["anio_graduacion"] = est["anio_graduacion"].map(lambda x: num(x, 0))
    ben["beneficiados"] = ben["beneficiados"].map(lambda x: num(x, 0))
    for df in (mf, uc, ben):
        df["anio"] = df["anio"].map(lambda x: num(x, 0))
    est["anio_ingreso"] = est["anio_ingreso"].map(lambda x: num(x, 0))

    alias = []
    for c in (c_muni, c_inst, c_act, c_estado, *c_otros.values()):
        alias += c.alias()
    alias = pd.DataFrame(alias, columns=["tipo", "ambito", "crudo", "normalizado", "filas"])

    metas_num_mf = {c: 2 for c in ("valor_unitario", "meta", "valor_meta", "ejecutado", "valor_ejecutado", "faltante", "valor_faltante", "adicional")}
    metas_num_uc = {**metas_num_mf, "reinversion": 2, "departamento": 2, "comite": 2}
    salidas = {
        "mf_base": fmt(mf, {"cantidad": 6, "valor": 2})[["anio", "municipio", "institucion", "tipo_beneficiario", "estado", "proyecto", "actividad", "asistio", "cantidad", "valor", "aportante"]],
        "uc_base": fmt(uc, {"cantidad": 6, "valor": 2})[["anio", "municipio", "institucion", "tipo_beneficiario", "estado", "proceso", "actividad", "asistio", "cantidad", "valor", "aportante"]],
        "beneficiados": ben[["anio", "municipio", "institucion", "sede", "beneficiados"]],
        "estudiantes": est[["anio_ingreso", "municipio", "institucion", "universidad", "programa", "genero", "estado", "financiador", "anio_graduacion", "nombre", "documento", "telefono", "correo", "acudiente", "tel_acudiente"]],
        "metas_mf": fmt(metas_mf, metas_num_mf),
        "metas_uc": fmt(metas_uc, metas_num_uc),
        "mapa_proyectos": pd.DataFrame(mapa, columns=["programa", "nombre_meta", "nombre_base"]).drop_duplicates(),
        "alias": alias.sort_values(["tipo", "ambito", "normalizado", "filas"], ascending=[True, True, True, False]),
        "auditoria": pd.DataFrame(columns=["fecha", "usuario", "accion", "detalle"]),
    }
    if saber11 is not None:
        salidas["saber11"] = saber11
    a.out.mkdir(parents=True, exist_ok=True)
    for nombre, df in salidas.items():
        df.to_csv(a.out / f"{nombre}.csv", index=False, encoding="utf-8", lineterminator="\n")

    # ---------- control ----------
    fallos = []

    def exige(ok, msg):
        p(("  OK    " if ok else "  FALLA ") + msg)
        if not ok:
            fallos.append(msg)

    out_mf, out_uc = salidas["mf_base"], salidas["uc_base"]
    v_mf, v_uc = out_mf["valor"].astype(float).sum(), out_uc["valor"].astype(float).sum()
    p("\n=== INVARIANTES (la normalización no puede cambiar totales) ===")
    exige(len(out_mf) == src["mf_filas"] and round(v_mf) == round(src["mf_valor"]), f"Modelos Flexibles: {len(out_mf)} filas, ${v_mf:,.0f} (origen {src['mf_filas']} / ${src['mf_valor']:,.0f})")
    exige(abs(out_mf["cantidad"].astype(float).sum() - src["mf_cant"]) < 0.01, "Modelos Flexibles: cantidad total intacta")
    exige(len(out_uc) == src["uc_filas"] and round(v_uc) == round(src["uc_valor"]), f"U Campo: {len(out_uc)} filas, ${v_uc:,.0f} (origen {src['uc_filas']} / ${src['uc_valor']:,.0f})")
    exige(abs(out_uc["cantidad"].astype(float).sum() - src["uc_cant"]) < 0.01, "U Campo: cantidad total intacta")
    exige(len(ben) == src["ben_filas"] and int(ben["beneficiados"].astype(float).sum()) == int(src["ben_total"]), f"Beneficiados: {len(ben)} filas, {int(ben['beneficiados'].astype(float).sum()):,}")
    exige(len(est) == src["est_filas"], f"Estudiantes (todos los aportantes): {len(est)} filas")
    if cruce:
        p("\n=== ESTADO DE ESTUDIANTES (Listado General) ===")
        p(f"  Cohortes en el Listado: {cruce['cohortes']} · {cruce['lista']} estudiantes")
        p(f"  Cruzados por nombre exacto: {cruce['exactos']} · por nombre parecido (mismo municipio y cohorte): {cruce['difusos']}")
        p(f"  Del Listado sin cruzar con el Excel de Drive (no se agregan: no traen financiador ni año de grado): {cruce['sin_cruce']}")
        p(f"  Estados que cambiaron: {sum(cruce['cambios'].values())}")
        for (antes, despues), n in cruce["cambios"].most_common():
            p(f"    {antes} -> {despues}: {n}")
        p(f"  Estados resultantes: {dict(est['estado'].value_counts())}")
    p(f"  Activos con ingreso en 2024 o antes pasados a '{ESTADO_PENDIENTE}': {n_a_pendiente}")
    p(f"  Estados finales: {dict(est['estado'].value_counts())}")
    p(f"  Financiador: {dict(est['financiador'].value_counts())}")
    exige(not sin_mapa, f"Todas las metas cruzan con la base (sin cruce: {sin_mapa})")

    p("\n=== DATOS PERSONALES (autorizado para publicarse) ===")
    con_nombre = int((est["nombre"] != "").sum())
    con_contacto = int((est["documento"] != "").sum())
    p(f"  Estudiantes con nombre: {con_nombre} de {len(est)}")
    p(f"  Estudiantes con documento/teléfono/correo/acudiente (cohortes del Listado General): {con_contacto}")

    if saber11 is not None:
        p("\n=== SABER 11 ===")
        n_inst = saber11["dane"].nunique()
        p(f"  Instituciones en el archivo de origen: {saber11_total}")
        p(f"  De esas, las que acompañamos (se publican): {n_inst} · excluidas por no ser nuestras: {len(saber11_excluidas)}")
        p(f"  Filas (institución x año, solo años con dato): {len(saber11)}")
        p(f"  Municipios: {sorted(saber11['municipio'].unique())}")
        if saber11_excluidas:
            p("  Excluidas (no están en mf/uc/beneficiados, revisar si falta un alias):")
            for m, i in saber11_excluidas:
                p(f"    {m} / {i}")

    p("\n=== FOTO DE REFERENCIA (informativa) ===")
    depto = sum(float(x) for df in (out_mf, out_uc) for x in df.loc[df["aportante"].map(plegar).str.startswith("depto"), "valor"])
    comite = sum(float(x) for df in (out_mf, out_uc) for x in df.loc[df["aportante"].map(plegar).str.contains("comite"), "valor"])
    for k, v in (("Consolidado", v_mf + v_uc), ("Depto. de Caldas", depto), ("Comité de Cafeteros", comite), ("Beneficiados", ben["beneficiados"].astype(float).sum()), ("Estudiantes", len(est))):
        ref = {"Consolidado": "consolidado", "Depto. de Caldas": "depto", "Comité de Cafeteros": "comite", "Beneficiados": "beneficiados", "Estudiantes": "estudiantes"}[k]
        p(f"  {k:<22}{v:>18,.0f}   {'= foto' if round(v) == FOTO[ref] else 'DIFIERE de la foto (' + format(FOTO[ref], ',') + ')'}")

    p("\n=== NORMALIZACIÓN APLICADA ===")
    for nombre, n, ej in reparadas:
        p(f"  Cantidades reparadas en {nombre}: {n} filas (el export multiplicó x1e8; p. ej. {ej})")
    cmax = max(out_mf["cantidad"].astype(float).max(), out_uc["cantidad"].astype(float).max())
    exige(cmax <= 1000, f"Cantidades en rango tras la reparación (máx {cmax:,.2f})")
    p(f"  Cantidad total: MF {out_mf['cantidad'].astype(float).sum():,.1f} · UC {out_uc['cantidad'].astype(float).sum():,.1f}")
    p(f"  Alias generados: {len(alias)} (tipos: {dict(alias['tipo'].value_counts())})")
    conv = out_mf[out_mf["asistio"] == "FALSE"]
    p(f"  Convocados que no asistieron (asistio=FALSE): {len(conv)} filas, ${conv['valor'].astype(float).sum():,.0f}")
    er = out_mf[(out_mf["actividad"].map(plegar) == "encuentro de rectores")]
    p(f"  'Encuentro de rectores': {er[er.asistio == 'TRUE']['cantidad'].astype(float).sum():,.0f} asistieron + {er[er.asistio == 'FALSE']['cantidad'].astype(float).sum():,.0f} convocados sin asistir")
    p(f"  tipo_beneficiario MF: {dict(out_mf['tipo_beneficiario'].value_counts())}")
    p(f"  tipo_beneficiario UC: {dict(out_uc['tipo_beneficiario'].value_counts())}")
    p(f"\n  Metas: Modelos Flexibles vigencia {a.vigencia_metas_mf} · Universidad en el Campo vigencia {a.vigencia_metas_uc} (confirmado con el equipo).")

    (a.out / "reporte_siembra.txt").write_text("\n".join(log), encoding="utf-8")
    p(f"\nCSV escritos en {a.out}")
    if fallos:
        p(f"\n[ERROR] {len(fallos)} control(es) fallaron.")
        sys.exit(1)


if __name__ == "__main__":
    main()
