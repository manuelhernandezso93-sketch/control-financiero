import copy
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta

import pandas as pd
import extra_streamlit_components as stx
import plotly.express as px
import streamlit as st

st.set_page_config(page_title="Control Financiero Personal", page_icon="💰", layout="wide")

# ==========================================
# ⚙️ CONSTANTES
# ==========================================
DIR_DATOS = "datos"
ARCHIVO_USUARIOS = os.path.join(DIR_DATOS, "usuarios.json")
ARCHIVO_LEGADO = "datos_financieros.json"  # archivo de la versión anterior (sin usuarios)

RE_USUARIO = re.compile(r"^[a-z0-9_]{3,20}$")
MIN_CLAVE = 8
ITERACIONES_HASH = 240_000
MAX_FALLOS = 5
BLOQUEO_SEG = 300

ARCHIVO_SESIONES = os.path.join(DIR_DATOS, "sesiones.json")
COOKIE_NOMBRE = "cf_sesion"
SESION_DIAS = 30

CATEGORIAS = {
    "Hogar": {
        "icono": "🏠", "tab": "🏠 Hogar y Servicios", "boton": "Agregar a Hogar",
        "placeholder": "Concepto (Ej: Mercado, Agua, Luz, Internet, Administración)",
    },
    "Educación": {
        "icono": "🎓", "tab": "🎓 Educación", "boton": "Agregar Gasto de Educación",
        "placeholder": "Concepto (Ej: Pensión, Matrícula, Útiles)",
        "beneficiario": "Beneficiario (Ej: Hijo 1, Hijo 2, Universidad)",
    },
    "Transporte": {
        "icono": "🚗", "tab": "🚗 Transporte", "boton": "Agregar Transporte",
        "placeholder": "Concepto (Ej: Gasolina, Pasajes, Mantenimiento)",
    },
    "Plataformas": {
        "icono": "🎬", "tab": "🎬 Plataformas / Suscripciones", "boton": "Agregar Plataforma",
        "placeholder": "Plataforma (Ej: Netflix, Spotify, Prime, Disney+)",
    },
    "Otros": {
        "icono": "📦", "tab": "📦 Otros", "boton": "Agregar a Otros",
        "placeholder": "Concepto",
    },
}


def fmt(x):
    return f"${x:,.0f} COP"


def nuevo_id():
    return uuid.uuid4().hex[:10]


# ==========================================
# 💾 ALMACENAMIENTO (atómico y con bloqueo)
# ==========================================
_LOCK = threading.RLock()


def leer_json(ruta, defecto):
    if not os.path.exists(ruta):
        return defecto
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        st.error(f"⚠️ El archivo '{ruta}' está dañado o ilegible. No se modificó para no perder datos; "
                 "revísalo o restaura una copia.")
        st.stop()


def escribir_json(ruta, contenido):
    carpeta = os.path.dirname(ruta) or "."
    os.makedirs(carpeta, exist_ok=True)
    with _LOCK:
        fd, tmp = tempfile.mkstemp(dir=carpeta, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(contenido, f, ensure_ascii=False, indent=2)
            os.replace(tmp, ruta)  # reemplazo atómico: nunca queda a medias
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise


# ==========================================
# 🔐 USUARIOS Y AUTENTICACIÓN
# ==========================================
def hash_clave(clave, sal):
    return hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), sal, ITERACIONES_HASH).hex()


def ruta_datos(usuario):
    # 'usuario' siempre pasa por RE_USUARIO, así que no hay path traversal
    if not RE_USUARIO.match(usuario):
        raise ValueError("Usuario inválido")
    return os.path.join(DIR_DATOS, f"{usuario}.json")


def crear_usuario(usuario, clave, clave2):
    usuario = usuario.strip().lower()
    if not RE_USUARIO.match(usuario):
        return False, "El usuario debe tener 3-20 caracteres: letras minúsculas, números o guion bajo."
    if len(clave) < MIN_CLAVE:
        return False, f"La contraseña debe tener al menos {MIN_CLAVE} caracteres."
    if clave != clave2:
        return False, "Las contraseñas no coinciden."
    with _LOCK:
        usuarios = leer_json(ARCHIVO_USUARIOS, {})
        if usuario in usuarios:
            return False, "Ese usuario ya existe."
        sal = os.urandom(16)
        usuarios[usuario] = {
            "sal": sal.hex(),
            "hash": hash_clave(clave, sal),
            "creado": datetime.now().isoformat(timespec="seconds"),
            "fallos": 0,
            "bloqueado_hasta": 0,
        }
        es_primero = len(usuarios) == 1
        escribir_json(ARCHIVO_USUARIOS, usuarios)
        # El primer usuario hereda los datos de la versión anterior (sin cuentas)
        if es_primero and os.path.exists(ARCHIVO_LEGADO) and not os.path.exists(ruta_datos(usuario)):
            os.makedirs(DIR_DATOS, exist_ok=True)
            shutil.copy(ARCHIVO_LEGADO, ruta_datos(usuario))
    return True, "Cuenta creada. Ya puedes iniciar sesión."


def verificar_credenciales(usuario, clave):
    usuario = usuario.strip().lower()
    with _LOCK:
        usuarios = leer_json(ARCHIVO_USUARIOS, {})
        u = usuarios.get(usuario) if RE_USUARIO.match(usuario) else None
        mensaje_generico = "Usuario o contraseña incorrectos."
        if u is None:
            hash_clave(clave, b"\x00" * 16)  # iguala tiempos para no revelar si el usuario existe
            return False, mensaje_generico
        ahora = time.time()
        if u.get("bloqueado_hasta", 0) > ahora:
            mins = int((u["bloqueado_hasta"] - ahora) // 60) + 1
            return False, f"Demasiados intentos. Cuenta bloqueada temporalmente, intenta en {mins} min."
        if hmac.compare_digest(hash_clave(clave, bytes.fromhex(u["sal"])), u["hash"]):
            u["fallos"], u["bloqueado_hasta"] = 0, 0
            escribir_json(ARCHIVO_USUARIOS, usuarios)
            return True, ""
        u["fallos"] = u.get("fallos", 0) + 1
        if u["fallos"] >= MAX_FALLOS:
            u["fallos"], u["bloqueado_hasta"] = 0, ahora + BLOQUEO_SEG
        escribir_json(ARCHIVO_USUARIOS, usuarios)
        return False, mensaje_generico


def cambiar_clave(usuario, actual, nueva, nueva2):
    if len(nueva) < MIN_CLAVE:
        return False, f"La nueva contraseña debe tener al menos {MIN_CLAVE} caracteres."
    if nueva != nueva2:
        return False, "Las contraseñas nuevas no coinciden."
    ok, msg = verificar_credenciales(usuario, actual)
    if not ok:
        return False, "La contraseña actual es incorrecta." if "bloqueada" not in msg else msg
    with _LOCK:
        usuarios = leer_json(ARCHIVO_USUARIOS, {})
        sal = os.urandom(16)
        usuarios[usuario]["sal"] = sal.hex()
        usuarios[usuario]["hash"] = hash_clave(nueva, sal)
        escribir_json(ARCHIVO_USUARIOS, usuarios)
    return True, "Contraseña actualizada."


# ==========================================
# 🍪 SESIONES PERSISTENTES (cookie + token en el servidor)
# ==========================================
# La cookie guarda solo un token aleatorio. El servidor guarda únicamente su hash (SHA-256),
# así que si alguien ve el archivo de sesiones no puede usar los tokens. Cerrar sesión lo revoca.
def _hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def crear_sesion(usuario):
    token = secrets.token_urlsafe(32)
    ahora = time.time()
    with _LOCK:
        sesiones = leer_json(ARCHIVO_SESIONES, {})
        sesiones = {h: s for h, s in sesiones.items() if s["expira"] > ahora}  # limpia vencidas
        sesiones[_hash_token(token)] = {"usuario": usuario, "expira": ahora + SESION_DIAS * 86400}
        escribir_json(ARCHIVO_SESIONES, sesiones)
    return token


def usuario_de_token(token):
    if not token or not isinstance(token, str):
        return None
    with _LOCK:
        s = leer_json(ARCHIVO_SESIONES, {}).get(_hash_token(token))
    if s and s["expira"] > time.time() and RE_USUARIO.match(s["usuario"]):
        return s["usuario"]
    return None


def revocar_token(token):
    if not token:
        return
    with _LOCK:
        sesiones = leer_json(ARCHIVO_SESIONES, {})
        if sesiones.pop(_hash_token(token), None) is not None:
            escribir_json(ARCHIVO_SESIONES, sesiones)


def revocar_otras_sesiones(usuario, token_actual):
    """Tras cambiar la contraseña, cierra las sesiones de otros dispositivos."""
    mantener = _hash_token(token_actual) if token_actual else None
    with _LOCK:
        sesiones = leer_json(ARCHIVO_SESIONES, {})
        sesiones = {h: s for h, s in sesiones.items() if s["usuario"] != usuario or h == mantener}
        escribir_json(ARCHIVO_SESIONES, sesiones)


def pantalla_acceso():
    st.title("🔒 Control Financiero Personal")
    st.caption("Cada usuario tiene sus propios datos, nadie más puede verlos ni editarlos.")
    tab_in, tab_new = st.tabs(["🔑 Iniciar sesión", "🆕 Crear cuenta"])

    with tab_in:
        with st.form("form_login"):
            usuario = st.text_input("Usuario")
            clave = st.text_input("Contraseña", type="password")
            if st.form_submit_button("Entrar"):
                ok, msg = verificar_credenciales(usuario, clave)
                if ok:
                    u = usuario.strip().lower()
                    token = crear_sesion(u)
                    st.session_state.usuario = u
                    st.session_state["_token_activo"] = token  # para poder revocarlo al salir
                    st.session_state["_token_nuevo"] = token   # se escribe en la cookie ya logueado
                    st.rerun()
                else:
                    st.error(msg)

    with tab_new:
        with st.form("form_registro", clear_on_submit=False):
            n_usuario = st.text_input("Usuario (3-20 caracteres: a-z, 0-9, _)")
            n_clave = st.text_input(f"Contraseña (mínimo {MIN_CLAVE} caracteres)", type="password")
            n_clave2 = st.text_input("Repite la contraseña", type="password")
            if st.form_submit_button("Crear cuenta"):
                ok, msg = crear_usuario(n_usuario, n_clave, n_clave2)
                (st.success if ok else st.error)(msg)


cookies = stx.CookieManager(key="gestor_cookies")

if "usuario" not in st.session_state:
    # El componente de cookies entrega su valor un instante después del primer render;
    # cuando llega, la app se re-ejecuta sola y aquí se restaura la sesión.
    token_cookie = cookies.get(COOKIE_NOMBRE)
    usuario_cookie = usuario_de_token(token_cookie)
    if usuario_cookie:
        st.session_state.usuario = usuario_cookie
        st.session_state["_token_activo"] = token_cookie
        st.rerun()
    if st.session_state.pop("_borrar_cookie", False):
        cookies.delete(COOKIE_NOMBRE, key="borrar_cookie")
    pantalla_acceso()
    st.stop()

USUARIO = st.session_state.usuario

# Se escribe la cookie sin hacer rerun inmediato, para que el componente alcance a ejecutarse
if "_token_nuevo" in st.session_state:
    cookies.set(COOKIE_NOMBRE, st.session_state.pop("_token_nuevo"),
                expires_at=datetime.now() + timedelta(days=SESION_DIAS), key="poner_cookie")


# ==========================================
# 📂 DATOS DEL USUARIO
# ==========================================
def datos_base():
    return {
        "mes_actual": datetime.now().strftime("%Y-%m"),
        "ingresos": [],
        "deudas": [],
        "movimientos": [],  # abonos a deudas y movimientos del colchón del mes
        "colchon": {"meta": 0, "ubicaciones": []},
        "gastos": {cat: [] for cat in CATEGORIAS},
        "historico_meses": [],
    }


def normalizar(datos):
    """Completa estructura faltante (incluidos niveles anidados) y asigna ids estables."""
    cambio = False
    base = datos_base()
    for k, v in base.items():
        if k not in datos:
            datos[k] = v
            cambio = True
    for k, v in base["colchon"].items():
        if k not in datos["colchon"]:
            datos["colchon"][k] = v
            cambio = True
    for cat in CATEGORIAS:
        if cat not in datos["gastos"]:
            datos["gastos"][cat] = []
            cambio = True
    listas = [datos["ingresos"], datos["deudas"], datos["movimientos"], datos["colchon"]["ubicaciones"]]
    listas += list(datos["gastos"].values())
    for lista in listas:
        for item in lista:
            if "id" not in item:
                item["id"] = nuevo_id()
                cambio = True
    return cambio


def guardar():
    escribir_json(ruta_datos(USUARIO), datos)


def cargar_datos():
    # Se recarga del disco en cada ejecución: así varias pestañas/dispositivos no trabajan con datos viejos
    d = leer_json(ruta_datos(USUARIO), None)
    if d is None:
        d = datos_base()
        cambio = True
    else:
        cambio = normalizar(d)
    return d, cambio


datos, _cambio = cargar_datos()
if _cambio:
    guardar()


def flash(msg, icono="✅"):
    st.session_state["_flash"] = (msg, icono)


if "_flash" in st.session_state:
    _m, _i = st.session_state.pop("_flash")
    st.toast(_m, icon=_i)


def eliminar_por_id(lista, item_id):
    lista[:] = [x for x in lista if x["id"] != item_id]


def mes_siguiente(mes):
    a, m = map(int, mes.split("-"))
    m += 1
    if m > 12:
        a, m = a + 1, 1
    return f"{a:04d}-{m:02d}"


# ==========================================
# 💰 CÁLCULOS
# ==========================================
def calcular(d):
    ingresos = sum(i["monto"] for i in d["ingresos"])
    todos = [it for lista in d["gastos"].values() for it in lista]
    gastos_pagados = sum(it["monto"] for it in todos if it.get("pagado", False))
    gastos_pendientes = sum(it["monto"] for it in todos if not it.get("pagado", False))
    deudas_pend = sum(x["saldo"] for x in d["deudas"])
    colchon = sum(u["monto"] for u in d["colchon"]["ubicaciones"])
    mov = d["movimientos"]
    abonos = sum(m["monto"] for m in mov if m["tipo"] == "abono_deuda")
    aportes = sum(m["monto"] for m in mov if m["tipo"] == "aporte_colchon")
    retiros = sum(m["monto"] for m in mov if m["tipo"] == "retiro_colchon")
    # Libre = ingresos del mes - gastos pagados - abonos a deudas - dinero neto enviado al colchón este mes
    disponible = ingresos - gastos_pagados - abonos - (aportes - retiros)
    return {
        "ingresos": ingresos, "gastos_pagados": gastos_pagados, "gastos_pendientes": gastos_pendientes,
        "deudas_pend": deudas_pend, "colchon": colchon, "abonos": abonos,
        "aportes_netos": aportes - retiros, "disponible": disponible,
    }


tot = calcular(datos)

# ==========================================
# 📌 BARRA LATERAL
# ==========================================
with st.sidebar:
    st.write(f"👤 **{USUARIO}**")
    st.write(f"📅 **Mes activo:** {datos['mes_actual']}")
    st.divider()

    with st.expander("🔄 Cierre mensual"):
        st.caption("Archiva el mes (ingresos, gastos, movimientos), desmarca los gastos como pendientes "
                   "y limpia ingresos y movimientos del mes. Las deudas y el colchón se conservan.")
        confirmar = st.checkbox("Confirmo que quiero cerrar el mes", key=f"conf_cierre_{datos['mes_actual']}")
        if st.button("Cerrar mes", disabled=not confirmar):
            datos["historico_meses"].append({
                "mes": datos["mes_actual"],
                "ingresos": copy.deepcopy(datos["ingresos"]),
                "gastos": copy.deepcopy(datos["gastos"]),
                "movimientos": copy.deepcopy(datos["movimientos"]),
                "colchon_saldo": tot["colchon"],
                "deudas_pendientes": tot["deudas_pend"],
                "totales": {k: tot[k] for k in ("ingresos", "gastos_pagados", "abonos", "disponible")},
            })
            for lista in datos["gastos"].values():
                for it in lista:
                    it["pagado"] = False
            datos["ingresos"] = []
            datos["movimientos"] = []
            datos["mes_actual"] = mes_siguiente(datos["mes_actual"])
            guardar()
            flash(f"Mes cerrado. Ahora estás en {datos['mes_actual']}.")
            st.rerun()

    with st.expander("🔑 Cambiar contraseña"):
        with st.form("form_cambio_clave", clear_on_submit=True):
            c_act = st.text_input("Contraseña actual", type="password")
            c_new = st.text_input("Nueva contraseña", type="password")
            c_new2 = st.text_input("Repite la nueva", type="password")
            if st.form_submit_button("Actualizar"):
                ok, msg = cambiar_clave(USUARIO, c_act, c_new, c_new2)
                if ok:
                    revocar_otras_sesiones(USUARIO, st.session_state.get("_token_activo"))
                (st.success if ok else st.error)(msg)

    st.divider()
    if st.button("🚪 Cerrar sesión"):
        revocar_token(st.session_state.get("_token_activo"))
        st.session_state.clear()
        st.session_state["_borrar_cookie"] = True
        st.rerun()

# ==========================================
# 💰 APLICACIÓN PRINCIPAL
# ==========================================
st.title("💰 Control Financiero Personal")

tab_resumen, tab_ingresos, tab_deudas, tab_gastos, tab_ahorro, tab_export = st.tabs([
    "📊 Resumen", "💵 Ingresos", "💳 Deudas", "🛒 Gastos", "🛡️ Colchón", "📁 Exportar e Histórico",
])

# ---------- RESUMEN ----------
with tab_resumen:
    st.header("📊 Resumen e Indicadores Clave")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("💵 Ingresos del mes", fmt(tot["ingresos"]))
    c2.metric("🛒 Gastos pagados", fmt(tot["gastos_pagados"]))
    c3.metric("💳 Deudas pendientes", fmt(tot["deudas_pend"]))
    c4.metric("💰 Libre disponible", fmt(tot["disponible"]))
    d1, d2, d3 = st.columns(3)
    d1.metric("⏳ Gastos por pagar", fmt(tot["gastos_pendientes"]))
    d2.metric("💸 Abonos a deudas (mes)", fmt(tot["abonos"]))
    d3.metric("🛡️ Colchón total", fmt(tot["colchon"]))
    st.caption("Libre disponible = ingresos − gastos pagados − abonos a deudas − aportes netos al colchón del mes.")

    st.divider()
    g1, g2 = st.columns(2)
    with g1:
        st.subheader("🛡️ Colchón por bolsillo")
        ubic = [u for u in datos["colchon"]["ubicaciones"] if u["monto"] > 0]
        if ubic:
            st.plotly_chart(px.pie(pd.DataFrame(ubic), values="monto", names="lugar", hole=0.4),
                            use_container_width=True)
        else:
            st.info("Aún no hay dinero en el colchón.")
    with g2:
        st.subheader("💳 Avance de pago de deudas")
        if datos["deudas"]:
            df = pd.DataFrame(datos["deudas"])
            df["Pagado"] = df["monto_inicial"] - df["saldo"]
            df = df.rename(columns={"saldo": "Pendiente"})
            fig = px.bar(df, x="acreedor", y=["Pagado", "Pendiente"], barmode="stack",
                         labels={"value": "Monto ($)", "variable": "Estado", "acreedor": "Acreedor"},
                         color_discrete_map={"Pagado": "#2ecc71", "Pendiente": "#e74c3c"})
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No hay deudas registradas.")

    st.subheader("🛒 Gastos por categoría")
    filas = [{"Categoría": cat, "Estado": "Pagado" if it.get("pagado") else "Pendiente", "Monto": it["monto"]}
             for cat, lista in datos["gastos"].items() for it in lista]
    if filas:
        st.plotly_chart(px.bar(pd.DataFrame(filas), x="Categoría", y="Monto", color="Estado", barmode="stack",
                               color_discrete_map={"Pagado": "#2ecc71", "Pendiente": "#f39c12"}),
                        use_container_width=True)
    else:
        st.info("No hay gastos registrados.")

# ---------- INGRESOS ----------
with tab_ingresos:
    st.header("💵 Ingresos del mes")
    with st.form("form_ingreso", clear_on_submit=True):
        fuente = st.text_input("Fuente (Ej: Salario, Freelance, Arriendo)")
        monto_i = st.number_input("Monto ($)", min_value=0, step=50000, value=0)
        if st.form_submit_button("➕ Agregar ingreso"):
            if not fuente.strip() or monto_i <= 0:
                st.error("Indica una fuente y un monto mayor a 0.")
            else:
                datos["ingresos"].append({"id": nuevo_id(), "fuente": fuente.strip(), "monto": monto_i})
                guardar()
                flash("Ingreso agregado.")
                st.rerun()
    st.divider()
    if not datos["ingresos"]:
        st.info("No hay ingresos registrados este mes.")
    for ing in datos["ingresos"]:
        a, b = st.columns([6, 1])
        a.write(f"• **{ing['fuente']}**: {fmt(ing['monto'])}")
        if b.button("❌", key=f"del_ing_{ing['id']}"):
            eliminar_por_id(datos["ingresos"], ing["id"])
            guardar()
            st.rerun()

# ---------- DEUDAS ----------
with tab_deudas:
    st.header("💳 Gestión de Deudas")
    with st.form("form_nueva_deuda", clear_on_submit=True):
        st.subheader("Registrar nueva deuda")
        a, b = st.columns(2)
        acreedor = a.text_input("Banco / Acreedor")
        monto_in = b.number_input("Monto inicial ($)", min_value=0, step=50000, value=0)
        if st.form_submit_button("➕ Agregar deuda"):
            if not acreedor.strip() or monto_in <= 0:
                st.error("Indica un acreedor y un monto mayor a 0.")
            else:
                datos["deudas"].append({"id": nuevo_id(), "acreedor": acreedor.strip(),
                                        "monto_inicial": monto_in, "saldo": monto_in})
                guardar()
                flash(f"Deuda '{acreedor.strip()}' agregada.")
                st.rerun()

    st.divider()
    if not datos["deudas"]:
        st.info("No hay deudas registradas.")
    for i, d in enumerate(datos["deudas"], start=1):
        c_info, c_abono, c_del = st.columns([4, 3, 1])
        with c_info:
            st.write(f"**{i}. {d['acreedor']}** | Inicial: {fmt(d['monto_inicial'])} | "
                     f"Pendiente: **{fmt(d['saldo'])}**")
            pct = 1 - d["saldo"] / d["monto_inicial"] if d["monto_inicial"] > 0 else 1.0
            st.progress(min(max(pct, 0.0), 1.0))
        with c_abono:
            with st.form(f"form_abono_{d['id']}", clear_on_submit=True):
                abono = st.number_input("Abono ($)", min_value=0, step=10000, value=0)
                if st.form_submit_button("💸 Abonar"):
                    if abono <= 0:
                        st.error("El abono debe ser mayor a 0.")
                    elif abono > d["saldo"]:
                        st.error(f"El abono supera el saldo pendiente ({fmt(d['saldo'])}).")
                    else:
                        d["saldo"] -= abono
                        datos["movimientos"].append({
                            "id": nuevo_id(), "tipo": "abono_deuda", "monto": abono,
                            "detalle": d["acreedor"], "fecha": datetime.now().isoformat(timespec="seconds"),
                        })
                        guardar()
                        flash(f"Abono de {fmt(abono)} registrado.")
                        st.rerun()
        with c_del:
            if st.button("❌", key=f"del_deuda_{d['id']}"):
                eliminar_por_id(datos["deudas"], d["id"])
                guardar()
                st.rerun()

# ---------- GASTOS ----------
def render_categoria(cat):
    cfg = CATEGORIAS[cat]
    lista = datos["gastos"][cat]
    with st.form(f"form_{cat}", clear_on_submit=True):
        beneficiario = st.text_input(cfg["beneficiario"]) if "beneficiario" in cfg else ""
        concepto = st.text_input(cfg["placeholder"])
        monto = st.number_input("Monto ($)", min_value=0, step=10000, value=0)
        if st.form_submit_button(f"➕ {cfg['boton']}"):
            concepto, beneficiario = concepto.strip(), beneficiario.strip()
            if not concepto or monto <= 0:
                st.error("Indica un concepto y un monto mayor a 0.")
            else:
                nombre = f"{beneficiario} - {concepto}" if beneficiario else concepto
                lista.append({"id": nuevo_id(), "concepto": nombre, "monto": monto, "pagado": False})
                guardar()
                flash("Gasto agregado.")
                st.rerun()
    st.write("---")
    if not lista:
        st.info("Sin gastos en esta categoría.")
    for item in lista:
        a, b = st.columns([6, 1])
        # La clave incluye el mes para que el cierre mensual reinicie el estado de los checkbox
        pagado = a.checkbox(f"{cfg['icono']} **{item['concepto']}**: {fmt(item['monto'])}",
                            value=item.get("pagado", False),
                            key=f"chk_{cat}_{item['id']}_{datos['mes_actual']}")
        if pagado != item.get("pagado", False):
            item["pagado"] = pagado
            guardar()
            st.rerun()
        if b.button("❌", key=f"del_{cat}_{item['id']}"):
            eliminar_por_id(lista, item["id"])
            guardar()
            st.rerun()


with tab_gastos:
    st.header("🛒 Gastos Categorizados")
    st.caption("Marca cada gasto como pagado para que cuente en el resumen.")
    subtabs = st.tabs([cfg["tab"] for cfg in CATEGORIAS.values()])
    for sub, cat in zip(subtabs, CATEGORIAS):
        with sub:
            render_categoria(cat)

# ---------- COLCHÓN ----------
with tab_ahorro:
    st.header("🛡️ Colchón de Emergencia")
    colchon = datos["colchon"]
    st.metric("Total acumulado", fmt(tot["colchon"]))

    with st.expander("🎯 Meta del colchón"):
        with st.form("form_meta"):
            meta = st.number_input("Meta ($)", min_value=0, step=100000, value=int(colchon.get("meta", 0)))
            if st.form_submit_button("Guardar meta"):
                colchon["meta"] = meta
                guardar()
                st.rerun()
    if colchon.get("meta", 0) > 0:
        st.progress(min(tot["colchon"] / colchon["meta"], 1.0))
        st.caption(f"{tot['colchon'] / colchon['meta']:.0%} de la meta de {fmt(colchon['meta'])}")

    with st.form("form_ub_colchon", clear_on_submit=True):
        operacion = st.radio("Operación", ["Depositar", "Retirar"], horizontal=True)
        lugar = st.selectbox("Entidad / Bolsillo", ["Nequi (Bolsillo)", "Bancolombia", "Daviplata", "Efectivo",
                                                    "Nu Bank", "Lulo Bank", "Otro"])
        lugar_custom = st.text_input("Si elegiste 'Otro', especifícalo:")
        monto_col = st.number_input("Monto ($)", min_value=0, step=10000, value=0)
        if st.form_submit_button("💾 Registrar"):
            l_final = lugar_custom.strip() if lugar == "Otro" else lugar
            if not l_final:
                st.error("Especifica el nombre del bolsillo.")
            elif monto_col <= 0:
                st.error("El monto debe ser mayor a 0.")
            else:
                bolsillo = next((u for u in colchon["ubicaciones"] if u["lugar"].lower() == l_final.lower()), None)
                if operacion == "Depositar":
                    if bolsillo:
                        bolsillo["monto"] += monto_col
                    else:
                        colchon["ubicaciones"].append({"id": nuevo_id(), "lugar": l_final, "monto": monto_col})
                    tipo = "aporte_colchon"
                elif bolsillo is None or monto_col > bolsillo["monto"]:
                    st.error("No hay saldo suficiente en ese bolsillo.")
                    tipo = None
                else:
                    bolsillo["monto"] -= monto_col
                    tipo = "retiro_colchon"
                if tipo:
                    datos["movimientos"].append({
                        "id": nuevo_id(), "tipo": tipo, "monto": monto_col,
                        "detalle": l_final, "fecha": datetime.now().isoformat(timespec="seconds"),
                    })
                    guardar()
                    flash(f"{operacion} registrado en {l_final}.")
                    st.rerun()

    st.write("---")
    st.subheader("🏦 Bolsillos registrados")
    if not colchon["ubicaciones"]:
        st.info("Aún no hay bolsillos.")
    for u in colchon["ubicaciones"]:
        a, b = st.columns([6, 1])
        a.write(f"• **{u['lugar']}**: {fmt(u['monto'])}")
        if b.button("❌", key=f"del_ub_{u['id']}"):
            eliminar_por_id(colchon["ubicaciones"], u["id"])
            guardar()
            st.rerun()

# ---------- EXPORTAR E HISTÓRICO ----------
def generar_excel():
    def df(lista):
        return pd.DataFrame(lista).drop(columns=["id"], errors="ignore")

    salida = io.BytesIO()
    with pd.ExcelWriter(salida, engine="openpyxl") as w:
        pd.DataFrame([
            {"Indicador": "Ingresos del mes", "Monto ($)": tot["ingresos"]},
            {"Indicador": "Gastos pagados", "Monto ($)": tot["gastos_pagados"]},
            {"Indicador": "Gastos por pagar", "Monto ($)": tot["gastos_pendientes"]},
            {"Indicador": "Abonos a deudas (mes)", "Monto ($)": tot["abonos"]},
            {"Indicador": "Deudas pendientes", "Monto ($)": tot["deudas_pend"]},
            {"Indicador": "Colchón de emergencia", "Monto ($)": tot["colchon"]},
            {"Indicador": "Libre disponible", "Monto ($)": tot["disponible"]},
        ]).to_excel(w, sheet_name="Resumen General", index=False)
        if datos["ingresos"]:
            df(datos["ingresos"]).to_excel(w, sheet_name="Ingresos", index=False)
        if datos["deudas"]:
            df(datos["deudas"]).to_excel(w, sheet_name="Deudas", index=False)
        if datos["colchon"]["ubicaciones"]:
            df(datos["colchon"]["ubicaciones"]).to_excel(w, sheet_name="Colchón", index=False)
        gastos = [{"Categoría": c, "Concepto": it["concepto"], "Monto": it["monto"],
                   "Pagado": "Sí" if it.get("pagado") else "No"}
                  for c, lista in datos["gastos"].items() for it in lista]
        if gastos:
            pd.DataFrame(gastos).to_excel(w, sheet_name="Gastos", index=False)
        if datos["movimientos"]:
            df(datos["movimientos"]).to_excel(w, sheet_name="Movimientos", index=False)
        hist = [{"Mes": h["mes"], **h.get("totales", {}), "Colchón": h.get("colchon_saldo", 0),
                 "Deudas pendientes": h.get("deudas_pendientes", 0)} for h in datos["historico_meses"]]
        if hist:
            pd.DataFrame(hist).to_excel(w, sheet_name="Histórico", index=False)
    return salida.getvalue()


with tab_export:
    st.header("📁 Exportar reporte a Excel")
    if st.button("📊 Generar reporte con los datos actuales"):
        st.session_state["excel_bytes"] = generar_excel()
    if "excel_bytes" in st.session_state:
        st.download_button("📥 Descargar reporte (.xlsx)", data=st.session_state["excel_bytes"],
                           file_name=f"Reporte_Financiero_{USUARIO}_{datos['mes_actual']}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    st.divider()
    st.subheader("📜 Histórico de meses anteriores")
    if not datos["historico_meses"]:
        st.info("Aún no has realizado ningún cierre mensual.")
    for h in reversed(datos["historico_meses"]):
        with st.expander(f"📅 Mes: {h['mes']}"):
            t = h.get("totales", {})
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Ingresos", fmt(t.get("ingresos", 0)))
            m2.metric("Gastos pagados", fmt(t.get("gastos_pagados", 0)))
            m3.metric("Libre", fmt(t.get("disponible", 0)))
            m4.metric("Colchón", fmt(h.get("colchon_saldo", 0)))
            filas = [{"Categoría": c, "Concepto": it["concepto"], "Monto": it["monto"],
                      "Pagado": "Sí" if it.get("pagado") else "No"}
                     for c, lista in h.get("gastos", {}).items() for it in lista]
            if filas:
                st.dataframe(pd.DataFrame(filas), use_container_width=True, hide_index=True)
