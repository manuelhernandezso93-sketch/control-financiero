import streamlit as st
import json
import os

# Configuración básica de la página
st.set_page_config(page_title="Control Financiero Personal", page_icon="💰", layout="centered")

# ==========================================
# 🔒 CONTROL DE ACCESO CON CONTRASEÑA
# ==========================================
# 🔑 CAMBIA "MiClaveSegura123" POR LA CONTRASEÑA QUE TÚ QUIERAS
CLAVE_CORRECTA = "03032809"

if "autenticado" not in st.session_state:
    st.session_state.autenticado = False

if not st.session_state.autenticado:
    st.title("🔒 Acceso Protegido")
    st.write("Por favor ingresa la contraseña para acceder a tu panel financiero.")
    
    with st.form("form_login"):
        clave = st.text_input("Contraseña:", type="password")
        btn_login = st.form_submit_button("🔑 Entrar")
        
        if btn_login:
            if clave == CLAVE_CORRECTA:
                st.session_state.autenticado = True
                st.success("¡Acceso concedido!")
                st.rerun()
            else:
                st.error("❌ Contraseña incorrecta. Inténtalo de nuevo.")
    
    # Detiene la ejecución aquí si no se ha iniciado sesión
    st.stop()

# ==========================================
# 📌 MENÚ LATERAL (BARRA DE NAVEGACIÓN)
# ==========================================
with st.sidebar:
    st.write("👤 **Sesión Iniciada**")
    if st.button("🔒 Cerrar Sesión"):
        st.session_state.autenticado = False
        st.rerun()

# ==========================================
# 📂 GESTIÓN DE DATOS (JSON)
# ==========================================
DATA_FILE = "datos_financieros.json"

def cargar_datos():
    base = {
        "deudas": [], 
        "ingresos": [], 
        "gastos": [], 
        "ahorros": [], 
        "colchon": {"meta": 0.0, "ubicaciones": []}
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

# ==========================================
# 💰 APLICACIÓN PRINCIPAL
# ==========================================
st.title("💰 Control Financiero Personal")

tab_resumen, tab_deudas, tab_movimientos, tab_ahorro = st.tabs([
    "📊 Resumen General", 
    "💳 Deudas y Pagos", 
    "💵 Ingresos y Gastos", 
    "🐷 Ahorro y Colchón"
])

# 📊 PESTAÑA 1: RESUMEN GENERAL
with tab_resumen:
    st.header("Estado Financiero Actual")
    
    total_ingresos = sum(item["monto"] for item in datos["ingresos"])
    total_gastos = sum(item["monto"] for item in datos["gastos"])
    total_deudas = sum(item["saldo"] for item in datos["deudas"])
    total_metas_ahorro = sum(item["saldo"] for item in datos["ahorros"])
    total_colchon = sum(u["monto"] for u in datos["colchon"]["ubicaciones"])
    total_ahorrado = total_metas_ahorro + total_colchon
    
    disponible = total_ingresos - total_gastos - total_ahorrado

    col1, col2 = st.columns(2)
    with col1:
        st.metric("Total Ingresos", f"${total_ingresos:,.0f} COP")
        st.metric("Deudas Pendientes", f"${total_deudas:,.0f} COP", delta_color="inverse")
        st.metric("🛡️ Colchón de Emergencia", f"${total_colchon:,.0f} COP")
    with col2:
        st.metric("Total Gastos", f"${total_gastos:,.0f} COP", delta_color="inverse")
        st.metric("🎯 Metas de Ahorro", f"${total_metas_ahorro:,.0f} COP")
        st.metric("Dinero Disponible Libre", f"${disponible:,.0f} COP")

# 💳 PESTAÑA 2: DEUDAS Y PAGOS
with tab_deudas:
    st.header("Gestión de Deudas")
    
    with st.form("form_deuda", clear_on_submit=True):
        st.subheader("Registrar Nueva Deuda")
        acreedor = st.text_input("Acreedor / Banco")
        monto = st.number_input("Monto Inicial ($)", min_value=0.0, step=10000.0)
        if st.form_submit_button("➕ Agregar Deuda"):
            if acreedor and monto > 0:
                datos["deudas"].append({"acreedor": acreedor, "monto_inicial": monto, "saldo": monto})
                guardar_datos(datos)
                st.success(f"Deuda con '{acreedor}' agregada.")
                st.rerun()
            else:
                st.warning("Completa el acreedor y un monto mayor a 0.")

    st.divider()
    st.subheader("Deudas Registradas")
    if not datos["deudas"]:
        st.info("No hay deudas registradas aún.")
    else:
        for i, d in enumerate(datos["deudas"]):
            porcentaje = 100 - (d["saldo"] / d["monto_inicial"] * 100) if d["monto_inicial"] > 0 else 100
            st.write(f"**[{i+1}] {d['acreedor']}** | Inicial: ${d['monto_inicial']:,.0f} | Pendiente: **${d['saldo']:,.0f}** ({porcentaje:.1f}% pagado)")
            st.progress(min(max(porcentaje / 100.0, 0.0), 1.0))
        
        st.divider()
        st.subheader("Registrar Abono")
        with st.form("form_pago", clear_on_submit=True):
            opciones_deudas = [f"{i+1}. {d['acreedor']} (Saldo: ${d['saldo']:,.0f})" for i, d in enumerate(datos["deudas"])]
            deuda_sel = st.selectbox("Selecciona la deuda a abonar", opciones_deudas)
            abono = st.number_input("Monto del Abono ($)", min_value=0.0, step=5000.0)
            if st.form_submit_button("💸 Registrar Pago"):
                if abono > 0 and opciones_deudas:
                    idx = int(deuda_sel.split(".")) - 1
                    deuda_obj = datos["deudas"][idx]
                    pago_real = min(abono, deuda_obj["saldo"])
                    deuda_obj["saldo"] -= pago_real
                    guardar_datos(datos)
                    st.success(f"Abonaste ${pago_real:,.0f} a '{deuda_obj['acreedor']}'. Saldo restante: ${deuda_obj['saldo']:,.0f}")
                    st.rerun()

# 💵 PESTAÑA 3: INGRESOS Y GASTOS
with tab_movimientos:
    col_ing, col_gas = st.columns(2)
    
    with col_ing:
        st.subheader("Registrar Ingreso")
        with st.form("form_ingreso", clear_on_submit=True):
            fuente = st.text_input("Fuente (Ej: Sueldo)")
            monto_ing = st.number_input("Monto ($)", min_value=0.0, step=10000.0, key="ing_monto")
            if st.form_submit_button("💵 Agregar Ingreso"):
                if fuente and monto_ing > 0:
                    datos["ingresos"].append({"fuente": fuente, "monto": monto_ing})
                    guardar_datos(datos)
                    st.success("Ingreso registrado.")
                    st.rerun()

    with col_gas:
        st.subheader("Registrar Gasto")
        with st.form("form_gasto", clear_on_submit=True):
            concepto = st.text_input("Concepto (Ej: Arriendo)")
            monto_gas = st.number_input("Monto ($)", min_value=0.0, step=10000.0, key="gas_monto")
            if st.form_submit_button("🛒 Agregar Gasto"):
                if concepto and monto_gas > 0:
                    datos["gastos"].append({"concepto": concepto, "monto": monto_gas})
                    guardar_datos(datos)
                    st.success("Gasto registrado.")
                    st.rerun()

# 🐷 PESTAÑA 4: AHORRO Y COLCHÓN DE EMERGENCIA
with tab_ahorro:
    st.header("🛡️ Colchón de Emergencia")
    colchon = datos["colchon"]
    total_actual_colchon = sum(u["monto"] for u in colchon["ubicaciones"])
    
    col_c1, col_c2 = st.columns(2)
    with col_c1:
        st.metric("Meta del Colchón", f"${colchon['meta']:,.0f} COP")
    with col_c2:
        st.metric("Acumulado Total", f"${total_actual_colchon:,.0f} COP")

    pct_colchon = (total_actual_colchon / colchon["meta"] * 100) if colchon["meta"] > 0 else 0.0
    st.progress(min(max(pct_colchon / 100.0, 0.0), 1.0))
    st.caption(f"Progreso global del Colchón: {pct_colchon:.1f}%")

    with st.expander("⚙️ Definir Meta General del Colchón"):
        nueva_meta = st.number_input("Monto Meta Deseado ($)", min_value=0.0, value=float(colchon["meta"]), step=50000.0)
        if st.button("💾 Guardar Meta"):
            datos["colchon"]["meta"] = nueva_meta
            guardar_datos(datos)
            st.success("Meta guardada.")
            st.rerun()

    st.subheader("📍 ¿Dónde está guardado tu Colchón?")
    
    with st.form("form_ubicacion_colchon", clear_on_submit=True):
        st.write("**Añadir dinero a una cuenta o bolsillo**")
        opcion_lugar = st.selectbox(
            "Selecciona o escribe la entidad / bolsillo:", 
            ["Nequi (Bolsillo)", "Bancolombia (Ahorros)", "Daviplata", "Efectivo", "Nu Bank", "Lulo Bank", "Otro (Escribir abajo)"]
        )
        lugar_personalizado = st.text_input("Si elegiste 'Otro', escribe el lugar aquí:")
        monto_ub = st.number_input("Monto a guardar en esta ubicación ($)", min_value=0.0, step=10000.0)
        
        if st.form_submit_button("➕ Guardar en esta ubicación"):
            lugar_final = lugar_personalizado.strip() if opcion_lugar.startswith("Otro") and lugar_personalizado else opcion_lugar
            if lugar_final and monto_ub > 0:
                encontrado = False
                for u in datos["colchon"]["ubicaciones"]:
                    if u["lugar"].lower() == lugar_final.lower():
                        u["monto"] += monto_ub
                        encontrado = True
                        break
                if not encontrado:
                    datos["colchon"]["ubicaciones"].append({"lugar": lugar_final, "monto": monto_ub})
                
                guardar_datos(datos)
                st.success(f"Guardados ${monto_ub:,.0f} en '{lugar_final}'.")
                st.rerun()

    if colchon["ubicaciones"]:
        st.write("---")
        st.write("### 🏦 Desglose actual de ubicaciones:")
        for i, u in enumerate(colchon["ubicaciones"]):
            col_l1, col_l2 = st.columns()
            with col_l1:
                st.write(f"• **{u['lugar']}**: ${u['monto']:,.0f} COP")
            with col_l2:
                if st.button("❌ Eliminar", key=f"del_ub_{i}"):
                    datos["colchon"]["ubicaciones"].pop(i)
                    guardar_datos(datos)
                    st.rerun()

    st.divider()
    st.header("🎯 Metas de Ahorro Específicas")
    
    with st.form("form_meta_ahorro", clear_on_submit=True):
        meta_nombre = st.text_input("Objetivo de Ahorro (Ej: Viaje, Fondo Carro)")
        meta_monto = st.number_input("Meta Total ($)", min_value=0.0, step=50000.0)
        monto_inicial_ahorro = st.number_input("Aporte Inicial ($)", min_value=0.0, step=10000.0)
        if st.form_submit_button("➕ Crear Meta de Ahorro"):
            if meta_nombre and meta_monto > 0:
                datos["ahorros"].append({"nombre": meta_nombre, "meta": meta_monto, "saldo": monto_inicial_ahorro})
                guardar_datos(datos)
                st.success(f"Meta '{meta_nombre}' creada.")
                st.rerun()

    if datos["ahorros"]:
        st.subheader("Tus Metas Activas")
        for i, a in enumerate(datos["ahorros"]):
            pct_meta = (a["saldo"] / a["meta"] * 100) if a["meta"] > 0 else 100.0
            st.write(f"**[{i+1}] {a['nombre']}** | Acumulado: **${a['saldo']:,.0f}** de ${a['meta']:,.0f} ({pct_meta:.1f}%)")
            st.progress(min(max(pct_meta / 100.0, 0.0), 1.0))
