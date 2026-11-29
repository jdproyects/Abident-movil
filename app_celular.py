# -*- coding: utf-8 -*-
"""ABIDENT Celular - Consulta de deudas por clínica y por doctor (solo lectura)."""
import hmac
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="ABIDENT", page_icon="🦷", layout="centered")
SIN_CLINICA = "(Sin clínica)"


def secreto(nombre, defecto=""):
    try:
        return str(st.secrets[nombre]).strip()
    except Exception:
        return defecto


URL = secreto("SUPABASE_URL").rstrip("/")
KEY = secreto("SUPABASE_KEY")   # clave PUBLICABLE (sb_publishable_...), nunca la secreta
PIN = secreto("PIN")
PAIS = secreto("CODIGO_PAIS", "54")   # código de país para los teléfonos (54 = Argentina)

if not URL or not KEY:
    st.error("Falta configurar SUPABASE_URL y SUPABASE_KEY en los 'Secrets' de la app.")
    st.stop()

# --- Acceso con PIN (si se configuró) ---
if PIN and not st.session_state.get("autorizado"):
    st.title("🦷 ABIDENT")
    pin = st.text_input("PIN de acceso", type="password")
    if pin:
        if hmac.compare_digest(pin, PIN):
            st.session_state["autorizado"] = True
            st.rerun()
        else:
            st.error("PIN incorrecto")
    st.stop()

HEADERS = {"apikey": KEY, "Authorization": f"Bearer {KEY}"}


def pedir(tabla, params):
    """Lee una tabla completa (Supabase entrega máx. 1000 filas por pedido)."""
    filas, desde = [], 0
    while True:
        r = requests.get(f"{URL}/rest/v1/{tabla}", params=params, timeout=15,
                         headers={**HEADERS, "Range-Unit": "items", "Range": f"{desde}-{desde + 999}"})
        r.raise_for_status()
        lote = r.json()
        filas += lote
        if len(lote) < 1000:
            return filas
        desde += 1000


@st.cache_data(ttl=30, show_spinner="Cargando datos...")
def cargar():
    doctores = pedir("doctores", {"select": "id,nombre,clinica,telefono", "order": "nombre"})
    ordenes = pedir("ordenes", {"select": "id,doctor_id,paciente,fecha_ingreso,monto_total,estado",
                                "estado": "neq.ELIMINADA"})
    pagos = pedir("pagos", {"select": "id,doctor_id,fecha,monto,metodo"})
    ajustes = pedir("ajustes", {"select": "id,doctor_id,fecha,monto,concepto"})
    return doctores, ordenes, pagos, ajustes


def fecha_dt(texto):
    try:
        return datetime.strptime(texto, "%d/%m/%Y")
    except (ValueError, TypeError):
        return datetime.min


def dinero(v):
    return f"${v:,.2f}"


def numero_whatsapp(tel):
    """Deja el número listo para WhatsApp (solo dígitos, con código de país).
    Argentina: 011 15 2345-6789, 11 2345 6789, +54 11 2345 6789 -> 5491123456789"""
    texto = str(tel or "").strip()
    d = re.sub(r"\D", "", texto)
    if not d:
        return ""
    if d.startswith("00"):
        d, internacional = d[2:], True
    else:
        internacional = texto.startswith("+") or (d.startswith(PAIS) and len(d) >= 12)
    if not internacional:
        d = d.lstrip("0")                      # quita el 0 del código de área
        if PAIS == "54" and len(d) == 12:      # quita el "15" de los celulares
            for a in (2, 3, 4):
                if d[a:a + 2] == "15":
                    d = d[:a] + d[a + 2:]
                    break
        d = PAIS + d
    if d.startswith("54") and not d.startswith("549"):
        d = "549" + d[2:]                      # WhatsApp usa 549 para celulares argentinos
    return d


def hoy():
    """Fecha actual en Argentina (UTC-3), aunque el servidor esté en otra zona horaria."""
    return datetime.now(timezone(timedelta(hours=-3)))


def mensaje_whatsapp(titulo, movs, saldo):
    """Texto del estado de cuenta, listo para enviar por WhatsApp."""
    lineas = ["*ABIDENT - Laboratorio Dental*",
              f"Estado de cuenta: {titulo}",
              f"Fecha: {hoy():%d/%m/%Y}", ""]
    if movs:
        lineas.append("Últimos movimientos:")
    for m in movs[-10:]:
        if m["Cargo"] > 0:
            lineas.append(f"• {m['Fecha']} - {m['Concepto']}: {dinero(m['Cargo'])}")
        else:
            lineas.append(f"• {m['Fecha']} - {m['Concepto']}: -{dinero(m['Abono'])}")
    lineas.append("")
    lineas.append(f"*DEUDA TOTAL: {dinero(saldo)}*" if saldo > 0.004 else "*Cuenta al día ✅*")
    return "\n".join(lineas)


st.title("🦷 ABIDENT")
st.caption("Estado de cuenta")
if st.button("🔄 Actualizar datos"):
    st.cache_data.clear()
    st.rerun()

try:
    doctores, ordenes, pagos, ajustes = cargar()
except Exception:
    st.error("No se pudo leer la nube. Verifique la conexión y la configuración.")
    st.stop()

if not doctores:
    st.info("Aún no hay doctores registrados.")
    st.stop()

nombre_de = {d["id"]: d["nombre"] for d in doctores}
clinica_de = {d["id"]: (d.get("clinica") or "").strip() or SIN_CLINICA for d in doctores}
telefono_de = {d["id"]: d.get("telefono") or "" for d in doctores}

cargos, abonos = {}, {}
for o in ordenes:
    cargos[o["doctor_id"]] = cargos.get(o["doctor_id"], 0.0) + float(o.get("monto_total") or 0)
for a in ajustes:   # deudas anteriores cargadas a mano
    cargos[a["doctor_id"]] = cargos.get(a["doctor_id"], 0.0) + float(a.get("monto") or 0)
for p in pagos:
    abonos[p["doctor_id"]] = abonos.get(p["doctor_id"], 0.0) + float(p.get("monto") or 0)


def estado_cuenta(ids, con_doctor, titulo, telefono=""):
    """Muestra el estado de cuenta de uno o varios doctores."""
    movs = []
    for o in ordenes:
        if o["doctor_id"] in ids:
            concepto = f"Orden #{int(o['id']):04d} - {o.get('paciente') or ''}"
            if con_doctor:
                concepto += f" ({nombre_de.get(o['doctor_id'], '')})"
            movs.append({"Fecha": o.get("fecha_ingreso"), "Concepto": concepto,
                         "Cargo": float(o.get("monto_total") or 0), "Abono": 0.0})
    for a in ajustes:
        if a["doctor_id"] in ids:
            concepto = (a.get("concepto") or "").strip() or "Deuda anterior"
            if con_doctor:
                concepto += f" ({nombre_de.get(a['doctor_id'], '')})"
            movs.append({"Fecha": a.get("fecha"), "Concepto": concepto,
                         "Cargo": float(a.get("monto") or 0), "Abono": 0.0})
    for p in pagos:
        if p["doctor_id"] in ids:
            concepto = f"Pago ({p.get('metodo') or ''})"
            if con_doctor:
                concepto += f" ({nombre_de.get(p['doctor_id'], '')})"
            movs.append({"Fecha": p.get("fecha"), "Concepto": concepto,
                         "Cargo": 0.0, "Abono": float(p.get("monto") or 0)})
    movs.sort(key=lambda m: fecha_dt(m["Fecha"]))

    saldo, tabla = 0.0, []
    for m in movs:
        saldo += m["Cargo"] - m["Abono"]
        tabla.append({"Fecha": m["Fecha"], "Concepto": m["Concepto"],
                      "Cargo": dinero(m["Cargo"]) if m["Cargo"] > 0 else "",
                      "Abono": dinero(m["Abono"]) if m["Abono"] > 0 else "",
                      "Saldo": dinero(saldo)})
    if saldo > 0.004:
        st.error(f"**DEUDA: {dinero(saldo)}**")
    else:
        st.success(f"**Al día** (saldo {dinero(saldo)})")
    numero = numero_whatsapp(telefono)
    st.link_button("📲 Enviar por WhatsApp" + (" al doctor" if numero else ""),
                   f"https://wa.me/{numero}?text=" + quote(mensaje_whatsapp(titulo, movs, saldo)))
    st.markdown("### Movimientos")
    if tabla:
        st.dataframe(pd.DataFrame(tabla), hide_index=True)
    else:
        st.info("No hay órdenes ni pagos.")


tab_res, tab_cli, tab_doc = st.tabs(["📋 Resumen", "🏥 Por clínica", "👨‍⚕️ Por doctor"])

with tab_res:
    agrupar = st.radio("Agrupar por:", ["Clínica", "Doctor"], horizontal=True)
    grupos = {}
    for d in doctores:
        clave = clinica_de[d["id"]] if agrupar == "Clínica" else d["nombre"]
        g = grupos.setdefault(clave, [0.0, 0.0])
        g[0] += cargos.get(d["id"], 0.0)
        g[1] += abonos.get(d["id"], 0.0)
    filas = [{agrupar: k, "Cargos": c, "Pagos": a, "Deuda": c - a} for k, (c, a) in grupos.items()]
    df = pd.DataFrame(filas).sort_values("Deuda", ascending=False)
    st.metric("Deuda total", dinero(df["Deuda"].sum()))
    con_deuda = df[df["Deuda"].abs() > 0.004].copy()
    if con_deuda.empty:
        st.success("Todo está al día.")
    else:
        for col in ("Cargos", "Pagos", "Deuda"):
            con_deuda[col] = con_deuda[col].map(dinero)
        st.dataframe(con_deuda, hide_index=True)

with tab_cli:
    clinicas = sorted(set(clinica_de.values()), key=str.lower)
    elegida = st.selectbox("Clínica:", ["-- Elige una clínica --"] + clinicas)
    if elegida != "-- Elige una clínica --":
        ids = {i for i, c in clinica_de.items() if c == elegida}
        st.caption("Doctores: " + ", ".join(sorted(nombre_de[i] for i in ids)))
        estado_cuenta(ids, con_doctor=True, titulo=f"Clínica {elegida}")

with tab_doc:
    por_nombre = {d["nombre"]: d["id"] for d in doctores}
    elegido = st.selectbox("Doctor:", ["-- Elige un doctor --"] + list(por_nombre))
    if elegido != "-- Elige un doctor --":
        did = por_nombre[elegido]
        st.caption(f"Clínica: {clinica_de[did]}")
        estado_cuenta({did}, con_doctor=False, titulo=elegido, telefono=telefono_de[did])
