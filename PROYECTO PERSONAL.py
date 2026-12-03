import streamlit as st
import json
import os
import pandas as pd
import io
import plotly.express as px
from datetime import datetime

# Configuración básica de la página
st.set_page_config(page_title="Control Financiero Personal", page_icon="💰", layout="wide")

# ==========================================
# 🔒 CONTROL DE ACCESO CON CONTRASEÑA
# ==========================================
CLAVE_CORRECTA = "MiClaveSegura123"

if "autenticado" not in st.session_state:
    st.session_state.autenticado = False

if not st.session_state.autenticado:
    st.title("🔒 Acceso Protegido")
    st.write("Ingresa tu contraseña para acceder a tus finanzas.")
    with st.form("form_login"):
        clave = st.text_input("Contraseña:", type="password")
        if st.form_submit_button("🔑 Entrar"):
            if clave == CLAVE_CORRECTA:
                st.session_state.autenticado = True
                st.success("¡Bienvenido!")
                st.rerun()
            else:
                st.error("❌ Contraseña incorrecta.")
    st.stop()

# ==========================================
# 📌 BARRA LATERAL (Cerrar Sesión & Cierre Mensual)
# ==========================================
DATA_FILE = "datos_financieros.json"

def cargar_datos():
    base = {
        "mes_actual": datetime.now().strftime("%Y-%m"),
        "deudas": [],
        "ingresos": [],
        "colchon": {"meta": 0.0, "ubicaciones": []},
        "gastos": {
            "Hogar": [],
            "Educación": [],
            "Transporte": [],
            "Plataformas": [],
            "Otros": []
        },
        "historico_meses": []
    }
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            datos = json.load(f)
            for clave in base:
                datos.setdefault(clave, base[clave])
            return datos
    return base

def guardar_datos(datos):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=4)

if "datos" not in st.session_state:
    st.session_state.datos = cargar_datos()

datos = st.session_state.datos

with st.sidebar:
    st.write(f"📅 **Mes Activo:** {datos['mes_actual']}")
    st.divider()
    
    # Botón Cierre Mensual
    if st.button("🔄 Cierre Mensual y Renovar Mes"):
        resumen_mes = {
            "mes": datos["mes_actual"],
            "ingresos": datos["ingresos"].copy(),
            "gastos": datos["gastos"].copy(),
            "colchon_saldo": sum(u["monto"] for u in datos["colchon"]["ubicaciones"])
        }
        datos["historico_meses"].append(resumen_mes)
        
        # Desmarcar pagos de plataformas y gastos
        for cat in datos["gastos"]:
            for item in datos["gastos"][cat]:
                item["pagado"] = False
        
        # Avanzar mes
        datos["ingresos"] = []
        datos["mes_actual"] = datetime.now().strftime("%Y-%m")
        guardar_datos(datos)
        st.success("¡Mes cerrado y renovado con éxito! Se archivó el historial.")
        st.rerun()

    st.divider()
    if st.button("🔒 Cerrar Sesión"):
        st.session_state.autenticado = False
        st.rerun()

# ==========================================
# 💰 CÁLCULOS GENERALES DE FINANZAS
# ==========================================
total_ingresos = sum(item["monto"] for item in datos["ingresos"])

total_gastos = 0
for cat, lista in datos["gastos"].items():
    total_gastos += sum(item["monto"] for item in lista if item.get("pagado", True))
    
total_deudas_pendientes = sum(d["saldo"] for d in datos["deudas"])
total_colchon = sum(u["monto"] for u in datos["colchon"]["ubicaciones"])
disponible = total_ingresos - total_gastos - total_colchon

# ==========================================
# 💰 APLICACIÓN PRINCIPAL
# ==========================================
st.title("💰 Control Financiero Personal")

tab_resumen, tab_deudas, tab_gastos, tab_ahorro, tab_export = st.tabs([
    "📊 Resumen & Gráficos", 
    "💳 Deudas y Pagos", 
    "🛒 Gastos Categorizados", 
    "🛡️ Colchón de Emergencia",
    "📁 Exportar e Histórico"
])

# ==========================================
# 📊 PESTAÑA 1: RESUMEN Y GRÁFICOS
# ==========================================
with tab_resumen:
    st.header("📊 Resumen e Indicadores Clave")
    
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("💵 Total Ingresos", f"${total_ingresos:,.0f} COP")
    col2.metric("🛒 Total Gastos (Pagados)", f"${total_gastos:,.0f} COP", delta_color="inverse")
    col3.metric("💳 Deudas Pendientes", f"${total_deudas_pendientes:,.0f} COP", delta_color="inverse")
    col4.metric("💰 Libre Disponible", f"${disponible:,.0f} COP")

    st.divider()
    g_col1, g_col2 = st.columns(2)
    
    # Gráfico 1: Distribución del Colchón
    with g_col1:
        st.subheader("🛡️ Distribución del Colchón por Bolsillo")
        if datos["colchon"]["ubicaciones"]:
            df_colchon = pd.DataFrame(datos["colchon"]["ubicaciones"])
            fig_colchon = px.pie(df_colchon, values="monto", names="lugar", hole=0.4, title="¿Dónde está guardado tu colchón?")
            st.plotly_chart(fig_colchon, use_container_width=True)
        else:
            st.info("No has agregado dinero a las ubicaciones del colchón.")

    # Gráfico 2: Avance del Pago de Deudas
    with g_col2:
        st.subheader("💳 Estado y Porcentaje Pagado de Deudas")
        if datos["deudas"]:
            df_deudas = pd.DataFrame(datos["deudas"])
            df_deudas["Pagado"] = df_deudas["monto_inicial"] - df_deudas["saldo"]
            df_deudas["% Pagado"] = (df_deudas["Pagado"] / df_deudas["monto_inicial"]) * 100
            
            fig_deudas = px.bar(
                df_deudas, 
                x="acreedor", 
                y=["Pagado", "saldo"], 
                title="Progreso de Pago (Pagado vs Pendiente)",
                labels={"value": "Monto ($)", "variable": "Estado", "acreedor": "Banco / Acreedor"},
                barmode="stack",
                color_discrete_map={"Pagado": "#2ecc71", "saldo": "#e74c3c"}
            )
            st.plotly_chart(fig_deudas, use_container_width=True)
        else:
            st.info("No hay deudas registradas.")

# ==========================================
# 💳 PESTAÑA 2: DEUDAS Y PAGOS
# ==========================================
with tab_deudas:
    st.header("💳 Gestión Completa de Deudas")
    
    with st.form("form_nueva_deuda", clear_on_submit=True):
        st.subheader("Registrar Nueva Deuda")
        c1, c2 = st.columns(2)
        acreedor = c1.text_input("Banco / Acreedor")
        monto_in = c2.number_input("Monto Inicial ($)", min_value=0.0, step=50000.0)
        if st.form_submit_button("➕ Agregar Deuda"):
            if acreedor and monto_in > 0:
                datos["deudas"].append({"acreedor": acreedor, "monto_inicial": monto_in, "saldo": monto_in})
                guardar_datos(datos)
                st.success(f"Deuda '{acreedor}' agregada.")
                st.rerun()

    st.divider()
    st.subheader("📋 Lista de Deudas")
    if not datos["deudas"]:
        st.info("No hay deudas registradas.")
    else:
        for i, d in enumerate(datos["deudas"]):
            pct = 100 - (d["saldo"] / d["monto_inicial"] * 100) if d["monto_inicial"] > 0 else 100
            col_d1, col_d2, col_d3 = st.columns()
            with col_d1:
                st.write(f"**{i+1}. {d['acreedor']}** | Inicial: ${d['monto_inicial']:,.0f} | Pendiente: **${d['saldo']:,.0f}**")
                st.progress(min(max(pct / 100.0, 0.0), 1.0))
            with col_d2:
                abono = st.number_input(f"Abonar a {d['acreedor']}", min_value=0.0, step=10000.0, key=f"ab_{i}")
                if st.button("💸 Abonar", key=f"btn_ab_{i}"):
                    if abono > 0:
                        d["saldo"] = max(0.0, d["saldo"] - abono)
                        guardar_datos(datos)
                        st.success(f"Abono de ${abono:,.0f} registrado.")
                        st.rerun()
            with col_d3:
                if st.button("❌ Eliminar", key=f"del_deuda_{i}"):
                    datos["deudas"].pop(i)
                    guardar_datos(datos)
                    st.rerun()

# ==========================================
# 🛒 PESTAÑA 3: GASTOS CATEGORIZADOS & CHECKLIST
# ==========================================
with tab_gastos:
    st.header("🛒 Gastos Categorizados & Suscripciones")
    
    subtab_hogar, subtab_edu, subtab_trans, subtab_plat = st.tabs([
        "🏠 Hogar y Servicios", 
        "🎓 Educación (Hijos / Univ)", 
        "🚗 Transporte", 
        "🎬 Plataformas / Suscripciones"
    ])

    # --- HOGAR ---
    with subtab_hogar:
        st.subheader("Gastos del Hogar")
        with st.form("form_hogar", clear_on_submit=True):
            concepto = st.text_input("Concepto (Ej: Mercado, Agua, Luz, Internet, Administración)")
            monto = st.number_input("Monto ($)", min_value=0.0, step=10000.0)
            if st.form_submit_button("➕ Agregar a Hogar"):
                if concepto and monto > 0:
                    datos["gastos"]["Hogar"].append({"concepto": concepto, "monto": monto, "pagado": False})
                    guardar_datos(datos)
                    st.rerun()
        
        st.write("---")
        for i, item in enumerate(datos["gastos"]["Hogar"]):
            c1, c2, c3 = st.columns()
            pagado = c1.checkbox(f"**{item['concepto']}**: ${item['monto']:,.0f} COP", value=item.get("pagado", False), key=f"hog_{i}")
            if pagado != item.get("pagado", False):
                item["pagado"] = pagado
                guardar_datos(datos)
                st.rerun()
            if c3.button("❌ Borrar", key=f"del_hog_{i}"):
                datos["gastos"]["Hogar"].pop(i)
                guardar_datos(datos)
                st.rerun()

    # --- EDUCACIÓN ---
    with subtab_edu:
        st.subheader("Gastos de Educación")
        with st.form("form_edu", clear_on_submit=True):
            hijo = st.text_input("Beneficiario / Hijo (Ej: Hijo 1, Hijo 2, Universidad)")
            concepto_edu = st.text_input("Concepto (Ej: Pensión, Matrícula, Útiles)")
            monto_edu = st.number_input("Monto ($)", min_value=0.0, step=10000.0)
            if st.form_submit_button("➕ Agregar Gastos de Educación"):
                if concepto_edu and monto_edu > 0:
                    nombre_completo = f"{hijo} - {concepto_edu}" if hijo else concepto_edu
                    datos["gastos"]["Educación"].append({"concepto": nombre_completo, "monto": monto_edu, "pagado": False})
                    guardar_datos(datos)
                    st.rerun()
        
        st.write("---")
        for i, item in enumerate(datos["gastos"]["Educación"]):
            c1, c2, c3 = st.columns()
            pagado = c1.checkbox(f"🎓 **{item['concepto']}**: ${item['monto']:,.0f} COP", value=item.get("pagado", False), key=f"edu_{i}")
            if pagado != item.get("pagado", False):
                item["pagado"] = pagado
                guardar_datos(datos)
                st.rerun()
            if c3.button("❌ Borrar", key=f"del_edu_{i}"):
                datos["gastos"]["Educación"].pop(i)
                guardar_datos(datos)
                st.rerun()

    # --- TRANSPORTE ---
    with subtab_trans:
        st.subheader("Gastos de Transporte")
        with st.form("form_trans", clear_on_submit=True):
            concepto_tr = st.text_input("Concepto (Ej: Gasolina, Pasajes, Mantenimiento)")
            monto_tr = st.number_input("Monto ($)", min_value=0.0, step=10000.0)
            if st.form_submit_button("➕ Agregar Transporte"):
                if concepto_tr and monto_tr > 0:
                    datos["gastos"]["Transporte"].append({"concepto": concepto_tr, "monto": monto_tr, "pagado": False})
                    guardar_datos(datos)
                    st.rerun()
        
        st.write("---")
        for i, item in enumerate(datos["gastos"]["Transporte"]):
            c1, c2, c3 = st.columns()
            pagado = c1.checkbox(f"🚗 **{item['concepto']}**: ${item['monto']:,.0f} COP", value=item.get("pagado", False), key=f"tr_{i}")
            if pagado != item.get("pagado", False):
                item["pagado"] = pagado
                guardar_datos(datos)
                st.rerun()
            if c3.button("❌ Borrar", key=f"del_tr_{i}"):
                datos["gastos"]["Transporte"].pop(i)
                guardar_datos(datos)
                st.rerun()

    # --- PLATAFORMAS ---
    with subtab_plat:
        st.subheader("Plataformas y Suscripciones (Checklist Mensual)")
        with st.form("form_plat", clear_on_submit=True):
            plat_nom = st.text_input("Plataforma (Ej: Netflix, Spotify, Prime, Disney+)")
            plat_monto = st.number_input("Costo Mensual ($)", min_value=0.0, step=5000.0)
            if st.form_submit_button("➕ Agregar Plataforma"):
                if plat_nom and plat_monto > 0:
                    datos["gastos"]["Plataformas"].append({"concepto": plat_nom, "monto": plat_monto, "pagado": False})
                    guardar_datos(datos)
                    st.rerun()
        
        st.write("---")
        for i, item in enumerate(datos["gastos"]["Plataformas"]):
            c1, c2, c3 = st.columns()
            pagado = c1.checkbox(f"🎬 **{item['concepto']}**: ${item['monto']:,.0f} COP", value=item.get("pagado", False), key=f"plat_{i}")
            if pagado != item.get("pagado", False):
                item["pagado"] = pagado
                guardar_datos(datos)
                st.rerun()
            if c3.button("❌ Borrar", key=f"del_plat_{i}"):
                datos["gastos"]["Plataformas"].pop(i)
                guardar_datos(datos)
                st.rerun()

# ==========================================
# 🛡️ PESTAÑA 4: COLCHÓN DE EMERGENCIA
# ==========================================
with tab_ahorro:
    st.header("🛡️ Colchón de Emergencia (Desglose por Entidad)")
    colchon = datos["colchon"]
    total_acumulado = sum(u["monto"] for u in colchon["ubicaciones"])
    
    st.metric("Total Acumulado en el Colchón", f"${total_acumulado:,.0f} COP")

    with st.form("form_ub_colchon", clear_on_submit=True):
        lugar = st.selectbox("Entidad / Bolsillo:", ["Nequi (Bolsillo)", "Bancolombia", "Daviplata", "Efectivo", "Nu Bank", "Lulo Bank", "Otro"])
        lugar_custom = st.text_input("Si elegiste 'Otro', especifícalo:")
        monto_col = st.number_input("Monto ($)", min_value=0.0, step=10000.0)
        if st.form_submit_button("➕ Guardar en Bolsillo"):
            l_final = lugar_custom if lugar == "Otro" and lugar_custom else lugar
            if l_final and monto_col > 0:
                encontrado = False
                for u in colchon["ubicaciones"]:
                    if u["lugar"].lower() == l_final.lower():
                        u["monto"] += monto_col
                        encontrado = True
                        break
                if not encontrado:
                    colchon["ubicaciones"].append({"lugar": l_final, "monto": monto_col})
                guardar_datos(datos)
                st.rerun()

    st.write("---")
    st.subheader("🏦 Bolsillos Registrados")
    for i, u in enumerate(colchon["ubicaciones"]):
        c1, c2 = st.columns()
        c1.write(f"• **{u['lugar']}**: ${u['monto']:,.0f} COP")
        if c2.button("❌ Eliminar", key=f"del_ub_{i}"):
            colchon["ubicaciones"].pop(i)
            guardar_datos(datos)
            st.rerun()

# ==========================================
# 📁 PESTAÑA 5: EXPORTAR E HISTÓRICO
# ==========================================
with tab_export:
    st.header("📁 Exportar Reporte a Excel")
    
    # Generar Excel en memoria garantizando al menos una hoja (Resumen General)
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        # 1. Hoja de Resumen (SIEMPRE visible para evitar el IndexError)
        df_resumen_exp = pd.DataFrame([
            {"Indicador": "Total Ingresos", "Monto ($)": total_ingresos},
            {"Indicador": "Total Gastos (Pagados)", "Monto ($)": total_gastos},
            {"Indicador": "Deudas Pendientes", "Monto ($)": total_deudas_pendientes},
            {"Indicador": "Colchón de Emergencia", "Monto ($)": total_colchon},
            {"Indicador": "Libre Disponible", "Monto ($)": disponible}
        ])
        df_resumen_exp.to_excel(writer, sheet_name="Resumen General", index=False)

        # 2. Hoja de Deudas (si existen)
        if datos["deudas"]:
            pd.DataFrame(datos["deudas"]).to_excel(writer, sheet_name="Deudas", index=False)

        # 3. Hoja de Colchón (si existen)
        if datos["colchon"]["ubicaciones"]:
            pd.DataFrame(datos["colchon"]["ubicaciones"]).to_excel(writer, sheet_name="Colchón", index=False)
        
        # 4. Hoja de Gastos (si existen)
        lista_gastos = []
        for cat, items in datos["gastos"].items():
            for it in items:
                lista_gastos.append({
                    "Categoría": cat, 
                    "Concepto": it["concepto"], 
                    "Monto": it["monto"], 
                    "Pagado": "Sí" if it.get("pagado", False) else "No"
                })
        if lista_gastos:
            pd.DataFrame(lista_gastos).to_excel(writer, sheet_name="Gastos", index=False)
            
    excel_data = output.getvalue()
    
    st.download_button(
        label="📥 Descargar Reporte Completo en Excel (.xlsx)",
        data=excel_data,
        file_name=f"Reporte_Financiero_{datos['mes_actual']}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    st.divider()
    st.subheader("📜 Histórico de Meses Anteriores")
    if not datos["historico_meses"]:
        st.info("Aún no has realizado ningún cierre mensual.")
    else:
        for h in datos["historico_meses"]:
            with st.expander(f"📅 Mes: {h['mes']}"):
                st.write(f"• Colchón Acumulado en este mes: **${h['colchon_saldo']:,.0f} COP**")
