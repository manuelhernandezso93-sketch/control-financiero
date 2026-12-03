import calendar
import copy
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta

import pandas as pd
import extra_streamlit_components as stx
import plotly.express as px
import streamlit as st

st.set_page_config(page_title="Control Financiero Personal", page_icon="💰", layout="centered")

# ==========================================
# ⚙️ CONSTANTES
# ==========================================
def _secreto(nombre):
    """Lee un secreto de Streamlit (secrets.toml / panel de Streamlit Cloud) o de una variable de entorno."""
    try:
        return st.secrets[nombre]
    except Exception:
        return os.environ.get(nombre)


# Si DATABASE_URL existe, los datos viven en una base de datos Postgres en la nube (persistente).
# Si no existe, se usan archivos JSON locales (solo recomendable en tu computador).
DB_URL = _secreto("DATABASE_URL")
CODIGO_INVITACION = _secreto("CODIGO_INVITACION")  # si está definido, hace falta para crear cuentas
RESERVADOS = {"usuarios", "sesiones"}  # nombres internos: no pueden ser nombres de usuario

DIR_DATOS = os.environ.get("DATOS_DIR", "datos")  # modo archivos: carpeta de datos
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
    return f"${x:,.0f}".replace(",", ".")


def nuevo_id():
    return uuid.uuid4().hex[:10]


# ==========================================
# 💾 ALMACENAMIENTO (atómico y con bloqueo)
# ==========================================
_LOCK = threading.RLock()


def _leer_archivo(ruta, defecto):
    if not os.path.exists(ruta):
        return defecto
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        st.error(f"⚠️ El archivo '{ruta}' está dañado o ilegible. No se modificó para no perder datos; "
                 "revísalo o restaura una copia.")
        st.stop()


def _error_db():
    st.error("⚠️ No se pudo conectar con la base de datos. Espera unos segundos y recarga la página.")
    st.stop()


@st.cache_resource(show_spinner=False)
def _pool():
    from psycopg2.pool import ThreadedConnectionPool
    pool = ThreadedConnectionPool(1, 5, DB_URL, connect_timeout=20)
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS kv (clave TEXT PRIMARY KEY, valor JSONB NOT NULL, "
                        "actualizado TIMESTAMPTZ NOT NULL DEFAULT now())")
        conn.commit()
    finally:
        pool.putconn(conn)
    return pool


def _db(sql, params=(), uno=False):
    import psycopg2
    for intento in range(2):
        pool = _pool()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                fila = cur.fetchone() if uno else None
            conn.commit()
            pool.putconn(conn)
            return fila
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            # Conexión caída (p. ej. la base se durmió por inactividad): se descarta y se reintenta una vez
            pool.putconn(conn, close=True)
            if intento == 1:
                raise
        except Exception:
            conn.rollback()
            pool.putconn(conn)
            raise


def leer_json(ruta, defecto):
    if DB_URL:
        try:
            fila = _db("SELECT valor FROM kv WHERE clave = %s", (os.path.basename(ruta),), uno=True)
        except Exception:
            _error_db()
        return fila[0] if fila else defecto
    return _leer_archivo(ruta, defecto)


def escribir_json(ruta, contenido):
    if DB_URL:
        from psycopg2.extras import Json
        try:
            _db("INSERT INTO kv (clave, valor) VALUES (%s, %s) "
                "ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor, actualizado = now()",
                (os.path.basename(ruta), Json(contenido)))
        except Exception:
            _error_db()
        return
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
    if not RE_USUARIO.match(usuario) or usuario in RESERVADOS:
        raise ValueError("Usuario inválido")
    return os.path.join(DIR_DATOS, f"{usuario}.json")


def crear_usuario(usuario, clave, clave2, importar=False, codigo=""):
    usuario = usuario.strip().lower()
    if CODIGO_INVITACION and not hmac.compare_digest(codigo.strip().encode(), str(CODIGO_INVITACION).encode()):
        return False, "Código de invitación incorrecto."
    if usuario in RESERVADOS:
        return False, "Ese nombre de usuario no está disponible."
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
        # Solo si el primer usuario lo pidió explícitamente, se importan los datos de la versión anterior
        if importar and es_primero and os.path.exists(ARCHIVO_LEGADO) and leer_json(ruta_datos(usuario), None) is None:
            escribir_json(ruta_datos(usuario), _leer_archivo(ARCHIVO_LEGADO, {}))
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
            hay_legado = os.path.exists(ARCHIVO_LEGADO) and not leer_json(ARCHIVO_USUARIOS, {})
            importar = st.checkbox("Importar mis datos de la versión anterior (datos_financieros.json)",
                                   value=False) if hay_legado else False
            n_codigo = st.text_input("Código de invitación", type="password") if CODIGO_INVITACION else ""
            if st.form_submit_button("Crear cuenta"):
                ok, msg = crear_usuario(n_usuario, n_clave, n_clave2, importar, n_codigo)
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
if st.session_state.pop("_globos", False):
    st.balloons()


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
# 🎨 ESTILO
# ==========================================
st.markdown(
    """
<style>
.block-container {padding-top: 1.5rem; padding-bottom: 4rem;}
div[data-testid="stHorizontalBlock"] {flex-wrap: nowrap !important; gap: .5rem;}
div[data-testid="stColumn"], div[data-testid="column"] {min-width: 0 !important;}
.hero {padding: 1.4rem 1.5rem; border-radius: 22px; color: #fff; margin: .5rem 0 1rem 0;
       box-shadow: 0 8px 24px rgba(0,0,0,.12);}
.hero.ok {background: linear-gradient(135deg, #10B981, #059669);}
.hero.alerta {background: linear-gradient(135deg, #F59E0B, #D97706);}
.hero.mal {background: linear-gradient(135deg, #F87171, #DC2626);}
.hero .etq {opacity: .9; font-size: .95rem;}
.hero .monto {font-size: 2.5rem; font-weight: 700; line-height: 1.15; letter-spacing: -.02em;}
.hero .msg {margin-top: .35rem; opacity: .95;}
.hero .barra {background: rgba(255,255,255,.3); border-radius: 99px; height: 8px; margin-top: .9rem;}
.hero .barra > div {background: #fff; height: 8px; border-radius: 99px;}
</style>
""",
    unsafe_allow_html=True,
)

PALETA = ["#10B981", "#3B82F6", "#F59E0B", "#EF4444", "#8B5CF6", "#14B8A6"]


def fmt_corto(x):
    s, a = ("-" if x < 0 else ""), abs(x)
    if a >= 1_000_000:
        return f"{s}${a / 1_000_000:.1f} M".replace(".", ",")
    if a >= 1_000:
        return f"{s}${a / 1_000:.0f} mil"
    return f"{s}${a:.0f}"


def limpiar(fig, altura=300):
    fig.update_layout(margin=dict(l=0, r=0, t=10, b=0), height=altura, legend_title_text="",
                      legend=dict(orientation="h", y=-0.15), xaxis_title=None,
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
    return fig


def mostrar(fig):
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def boton_eliminar(key, al_confirmar, texto="¿Eliminar este registro?"):
    with st.popover("🗑️", use_container_width=True):
        st.write(texto)
        if st.button("Sí, eliminar", key=key, type="primary", use_container_width=True):
            al_confirmar()
            guardar()
            st.rerun()


# ==========================================
# 🪟 DIÁLOGOS ("Agregar ...")
# ==========================================
@st.dialog("Nuevo ingreso")
def dlg_ingreso():
    with st.form("form_ingreso", clear_on_submit=True):
        fuente = st.text_input("Fuente", placeholder="Salario, Freelance, Arriendo…")
        monto = st.number_input("Monto ($)", min_value=0, step=50000, value=0)
        if st.form_submit_button("Guardar", type="primary", use_container_width=True):
            if not fuente.strip() or monto <= 0:
                st.error("Indica una fuente y un monto mayor a 0.")
            else:
                datos["ingresos"].append({"id": nuevo_id(), "fuente": fuente.strip(), "monto": monto})
                guardar()
                flash("Ingreso agregado.")
                st.rerun()


@st.dialog("Nuevo gasto")
def dlg_gasto(cat):
    cfg = CATEGORIAS[cat]
    with st.form(f"form_{cat}", clear_on_submit=True):
        beneficiario = st.text_input(cfg["beneficiario"]) if "beneficiario" in cfg else ""
        concepto = st.text_input("Concepto", placeholder=cfg["placeholder"])
        monto = st.number_input("Monto ($)", min_value=0, step=10000, value=0)
        if st.form_submit_button("Guardar", type="primary", use_container_width=True):
            concepto, beneficiario = concepto.strip(), beneficiario.strip()
            if not concepto or monto <= 0:
                st.error("Indica un concepto y un monto mayor a 0.")
            else:
                nombre = f"{beneficiario} - {concepto}" if beneficiario else concepto
                datos["gastos"][cat].append({"id": nuevo_id(), "concepto": nombre, "monto": monto, "pagado": False})
                guardar()
                flash("Gasto agregado.")
                st.rerun()


@st.dialog("Nueva deuda")
def dlg_deuda():
    with st.form("form_nueva_deuda", clear_on_submit=True):
        acreedor = st.text_input("Banco / Acreedor")
        monto = st.number_input("Monto inicial ($)", min_value=0, step=50000, value=0)
        if st.form_submit_button("Guardar", type="primary", use_container_width=True):
            if not acreedor.strip() or monto <= 0:
                st.error("Indica un acreedor y un monto mayor a 0.")
            else:
                datos["deudas"].append({"id": nuevo_id(), "acreedor": acreedor.strip(),
                                        "monto_inicial": monto, "saldo": monto})
                guardar()
                flash(f"Deuda '{acreedor.strip()}' agregada.")
                st.rerun()


@st.dialog("Abonar a deuda")
def dlg_abono(deuda_id):
    d = next((x for x in datos["deudas"] if x["id"] == deuda_id), None)
    if d is None:
        st.error("No se encontró la deuda.")
        return
    st.write(f"**{d['acreedor']}** · Pendiente: **{fmt(d['saldo'])}**")
    with st.form(f"form_abono_{deuda_id}", clear_on_submit=True):
        abono = st.number_input("Monto del abono ($)", min_value=0, step=10000, value=0)
        if st.form_submit_button("Registrar abono", type="primary", use_container_width=True):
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
                if d["saldo"] == 0:
                    flash(f"¡Terminaste de pagar {d['acreedor']}! 🎉", "🎉")
                    st.session_state["_globos"] = True
                else:
                    flash(f"Abono de {fmt(abono)} registrado.")
                st.rerun()


@st.dialog("Movimiento del colchón")
def dlg_colchon():
    colchon = datos["colchon"]
    with st.form("form_ub_colchon", clear_on_submit=True):
        operacion = st.radio("Operación", ["Depositar", "Retirar"], horizontal=True)
        lugar = st.selectbox("Entidad / Bolsillo", ["Nequi (Bolsillo)", "Bancolombia", "Daviplata", "Efectivo",
                                                    "Nu Bank", "Lulo Bank", "Otro"])
        lugar_custom = st.text_input("Si elegiste 'Otro', especifícalo:")
        monto = st.number_input("Monto ($)", min_value=0, step=10000, value=0)
        if st.form_submit_button("Registrar", type="primary", use_container_width=True):
            l_final = lugar_custom.strip() if lugar == "Otro" else lugar
            if not l_final:
                st.error("Especifica el nombre del bolsillo.")
            elif monto <= 0:
                st.error("El monto debe ser mayor a 0.")
            else:
                bolsillo = next((u for u in colchon["ubicaciones"] if u["lugar"].lower() == l_final.lower()), None)
                tipo = None
                if operacion == "Depositar":
                    if bolsillo:
                        bolsillo["monto"] += monto
                    else:
                        colchon["ubicaciones"].append({"id": nuevo_id(), "lugar": l_final, "monto": monto})
                    tipo = "aporte_colchon"
                elif bolsillo is None or monto > bolsillo["monto"]:
                    st.error("No hay saldo suficiente en ese bolsillo.")
                else:
                    bolsillo["monto"] -= monto
                    tipo = "retiro_colchon"
                if tipo:
                    datos["movimientos"].append({
                        "id": nuevo_id(), "tipo": tipo, "monto": monto, "detalle": l_final,
                        "fecha": datetime.now().isoformat(timespec="seconds"),
                    })
                    guardar()
                    flash(f"{operacion} registrado en {l_final}.")
                    st.rerun()


@st.dialog("Meta del colchón")
def dlg_meta():
    with st.form("form_meta"):
        meta = st.number_input("Meta ($)", min_value=0, step=100000, value=int(datos["colchon"].get("meta", 0)))
        if st.form_submit_button("Guardar meta", type="primary", use_container_width=True):
            datos["colchon"]["meta"] = meta
            guardar()
            flash("Meta actualizada.", "🎯")
            st.rerun()


# ==========================================
# 🧭 ENCABEZADO Y PESTAÑAS
# ==========================================
st.markdown(f"### 💰 Hola, {USUARIO}")
st.caption(f"Mes activo: {datos['mes_actual']}")

tab_inicio, tab_mov, tab_deudas, tab_ahorro, tab_mas = st.tabs(
    ["🏠 Inicio", "🔁 Movimientos", "💳 Deudas", "🛡️ Ahorro", "⚙️ Más"]
)

# ---------- INICIO ----------
with tab_inicio:
    ing, disp = tot["ingresos"], tot["disponible"]
    hoy = datetime.now()
    en_mes_actual = datos["mes_actual"] == hoy.strftime("%Y-%m")
    dias = calendar.monthrange(hoy.year, hoy.month)[1] - hoy.day + 1
    if ing <= 0:
        clase, pct, msg = "ok", 0, "Agrega tu primer ingreso para empezar 🌱"
    elif disp < 0:
        clase, pct, msg = "mal", 100, "Este mes salió más dinero del que entró. Revisa tus gastos 👀"
    else:
        pct = min(disp / ing * 100, 100)
        clase = "alerta" if pct < 15 else "ok"
        msg = "Queda poco, ve con calma 🙏" if clase == "alerta" else "Vas bien 👍"
        if en_mes_actual:
            msg += f" · te quedan {dias} días del mes"
    st.markdown(
        f'<div class="hero {clase}"><div class="etq">Libre este mes</div>'
        f'<div class="monto">{fmt(disp)}</div><div class="msg">{msg}</div>'
        f'<div class="barra"><div style="width:{pct:.0f}%"></div></div></div>',
        unsafe_allow_html=True,
    )

    sin_datos = not (datos["ingresos"] or datos["deudas"] or datos["colchon"]["ubicaciones"]
                     or any(datos["gastos"].values()) or datos["historico_meses"])
    if sin_datos:
        st.info("👋 ¡Bienvenido! Empieza en **Movimientos** agregando tus ingresos y gastos del mes.")

    a, b = st.columns(2)
    with a.container(border=True):
        st.metric("Gastos pagados", fmt(tot["gastos_pagados"]))
    with b.container(border=True):
        st.metric("Por pagar", fmt(tot["gastos_pendientes"]))
    c, d = st.columns(2)
    with c.container(border=True):
        st.metric("Deudas pendientes", fmt(tot["deudas_pend"]))
    with d.container(border=True):
        st.metric("Colchón", fmt(tot["colchon"]))

    with st.expander("¿Cómo se calcula lo libre?"):
        st.write(f"Ingresos {fmt(ing)} − gastos pagados {fmt(tot['gastos_pagados'])} − abonos a deudas "
                 f"{fmt(tot['abonos'])} − aportes netos al colchón {fmt(tot['aportes_netos'])}.")

    with st.expander("📈 Ver gráficos"):
        ubic = [u for u in datos["colchon"]["ubicaciones"] if u["monto"] > 0]
        if ubic:
            st.markdown("**Colchón por bolsillo**")
            fig = px.pie(pd.DataFrame(ubic), values="monto", names="lugar", hole=0.6,
                         color_discrete_sequence=PALETA)
            fig.update_traces(textinfo="percent")
            fig.update_layout(annotations=[dict(text=fmt_corto(tot["colchon"]), x=0.5, y=0.5,
                                                font_size=20, showarrow=False)])
            mostrar(limpiar(fig))
        if datos["deudas"]:
            st.markdown("**Avance de pago de deudas**")
            df = pd.DataFrame(datos["deudas"])
            df["Pagado"] = df["monto_inicial"] - df["saldo"]
            df = df.rename(columns={"saldo": "Pendiente"})
            fig = px.bar(df, x="acreedor", y=["Pagado", "Pendiente"], barmode="stack",
                         color_discrete_map={"Pagado": "#10B981", "Pendiente": "#EF4444"})
            fig.update_layout(yaxis_title=None)
            mostrar(limpiar(fig))
        filas = [{"Categoría": cat, "Estado": "Pagado" if it.get("pagado") else "Pendiente", "Monto": it["monto"]}
                 for cat, lista in datos["gastos"].items() for it in lista]
        if filas:
            st.markdown("**Gastos por categoría**")
            fig = px.bar(pd.DataFrame(filas), x="Categoría", y="Monto", color="Estado", barmode="stack",
                         color_discrete_map={"Pagado": "#10B981", "Pendiente": "#F59E0B"})
            fig.update_layout(yaxis_title=None)
            mostrar(limpiar(fig))
        if not (ubic or datos["deudas"] or filas):
            st.info("Aquí aparecerán tus gráficos cuando registres datos.")


# ---------- MOVIMIENTOS ----------
def render_ingresos():
    st.markdown(f"**Total del mes:** {fmt(tot['ingresos'])}")
    if st.button("➕ Agregar ingreso", type="primary", use_container_width=True, key="btn_add_ing"):
        dlg_ingreso()
    if not datos["ingresos"]:
        st.info("Aún no tienes ingresos este mes. Agrega el primero 🌱")
    for ing in datos["ingresos"]:
        a, b = st.columns([5, 1], vertical_alignment="center")
        a.write(f"💵 **{ing['fuente']}** · {fmt(ing['monto'])}")
        with b:
            boton_eliminar(f"del_ing_{ing['id']}", lambda i=ing: eliminar_por_id(datos["ingresos"], i["id"]))


def render_categoria(cat):
    cfg = CATEGORIAS[cat]
    lista = datos["gastos"][cat]
    total_cat = sum(it["monto"] for it in lista)
    pagado_cat = sum(it["monto"] for it in lista if it.get("pagado", False))
    if lista:
        st.progress(pagado_cat / total_cat if total_cat else 0.0,
                    text=f"Pagado {fmt(pagado_cat)} de {fmt(total_cat)}")
    if st.button("➕ Agregar gasto", type="primary", use_container_width=True, key=f"btn_add_{cat}"):
        dlg_gasto(cat)
    if not lista:
        st.info("Sin gastos en esta categoría todavía.")
    for item in lista:
        a, b = st.columns([5, 1], vertical_alignment="center")
        # La clave incluye el mes para que el cierre mensual reinicie el estado de los checkbox
        pagado = a.checkbox(f"{item['concepto']} · {fmt(item['monto'])}",
                            value=item.get("pagado", False),
                            key=f"chk_{cat}_{item['id']}_{datos['mes_actual']}")
        if pagado != item.get("pagado", False):
            item["pagado"] = pagado
            guardar()
            st.rerun()
        with b:
            boton_eliminar(f"del_{cat}_{item['id']}", lambda i=item, c=cat: eliminar_por_id(datos["gastos"][c], i["id"]))


with tab_mov:
    opciones = ["Ingresos"] + list(CATEGORIAS)
    seleccion = st.pills(
        "Categoría", opciones, default="Ingresos", key="pill_categoria", label_visibility="collapsed",
        format_func=lambda o: "💵 Ingresos" if o == "Ingresos" else f"{CATEGORIAS[o]['icono']} {o}",
    ) or "Ingresos"
    if seleccion == "Ingresos":
        render_ingresos()
    else:
        st.caption("Marca cada gasto como pagado para que cuente en tu resumen.")
        render_categoria(seleccion)

# ---------- DEUDAS ----------
with tab_deudas:
    st.markdown(f"**Pendiente total:** {fmt(tot['deudas_pend'])}")
    if st.button("➕ Nueva deuda", type="primary", use_container_width=True, key="btn_add_deuda"):
        dlg_deuda()
    if not datos["deudas"]:
        st.info("Aún no tienes deudas registradas 🎉")
    for d in datos["deudas"]:
        with st.container(border=True):
            pct = 1 - d["saldo"] / d["monto_inicial"] if d["monto_inicial"] > 0 else 1.0
            pct = min(max(pct, 0.0), 1.0)
            st.markdown(f"**{d['acreedor']}**")
            st.progress(pct, text=f"{pct:.0%} pagado")
            m1, m2 = st.columns(2)
            m1.metric("Pendiente", fmt(d["saldo"]))
            m2.metric("Inicial", fmt(d["monto_inicial"]))
            b1, b2 = st.columns([4, 1])
            if d["saldo"] > 0:
                if b1.button("💸 Abonar", key=f"btn_ab_{d['id']}", use_container_width=True):
                    dlg_abono(d["id"])
            else:
                b1.success("¡Pagada! 🎉")
            with b2:
                boton_eliminar(f"del_deuda_{d['id']}", lambda x=d: eliminar_por_id(datos["deudas"], x["id"]),
                               "¿Eliminar esta deuda?")

# ---------- AHORRO ----------
with tab_ahorro:
    colchon = datos["colchon"]
    with st.container(border=True):
        st.metric("Total en tu colchón", fmt(tot["colchon"]))
        meta = colchon.get("meta", 0)
        if meta > 0:
            avance = min(tot["colchon"] / meta, 1.0)
            st.progress(avance, text=f"{tot['colchon'] / meta:.0%} de tu meta de {fmt(meta)}")
        else:
            st.caption("Aún no has definido una meta. Ponerte una ayuda a mantener el rumbo 🎯")
    b1, b2 = st.columns([3, 2])
    if b1.button("➕ Depositar / Retirar", type="primary", use_container_width=True, key="btn_colchon"):
        dlg_colchon()
    if b2.button("🎯 Meta", use_container_width=True, key="btn_meta"):
        dlg_meta()
    st.subheader("Tus bolsillos")
    if not colchon["ubicaciones"]:
        st.info("Aún no tienes dinero guardado. Cada peso cuenta 🌱")
    for u in colchon["ubicaciones"]:
        a, b = st.columns([5, 1], vertical_alignment="center")
        a.write(f"🏦 **{u['lugar']}** · {fmt(u['monto'])}")
        with b:
            boton_eliminar(f"del_ub_{u['id']}", lambda x=u: eliminar_por_id(colchon["ubicaciones"], x["id"]),
                           "¿Eliminar este bolsillo?")


# ---------- MÁS ----------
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


with tab_mas:
    if DB_URL:
        st.caption("💾 Almacenamiento: base de datos en la nube ✅")
    else:
        st.caption("⚠️ Almacenamiento: archivos locales (se pierden si el servidor se reinicia)")
    with st.expander("📥 Exportar a Excel"):
        if st.button("Generar reporte con los datos actuales", use_container_width=True):
            st.session_state["excel_bytes"] = generar_excel()
        if "excel_bytes" in st.session_state:
            st.download_button("Descargar reporte (.xlsx)", data=st.session_state["excel_bytes"],
                               file_name=f"Reporte_Financiero_{USUARIO}_{datos['mes_actual']}.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               use_container_width=True)

    with st.expander("📜 Histórico de meses anteriores"):
        if not datos["historico_meses"]:
            st.info("Aún no has cerrado ningún mes.")
        for h in reversed(datos["historico_meses"]):
            st.markdown(f"**📅 {h['mes']}**")
            t = h.get("totales", {})
            m1, m2 = st.columns(2)
            m1.metric("Ingresos", fmt(t.get("ingresos", 0)))
            m2.metric("Gastos pagados", fmt(t.get("gastos_pagados", 0)))
            m3, m4 = st.columns(2)
            m3.metric("Libre", fmt(t.get("disponible", 0)))
            m4.metric("Colchón", fmt(h.get("colchon_saldo", 0)))
            filas = [{"Categoría": c, "Concepto": it["concepto"], "Monto": it["monto"],
                      "Pagado": "Sí" if it.get("pagado") else "No"}
                     for c, lista in h.get("gastos", {}).items() for it in lista]
            if filas:
                st.dataframe(pd.DataFrame(filas), use_container_width=True, hide_index=True)
            st.divider()

    with st.expander("🔄 Cierre mensual"):
        st.caption("Archiva el mes (ingresos, gastos, movimientos), desmarca los gastos como pendientes "
                   "y limpia ingresos y movimientos. Las deudas y el colchón se conservan.")
        confirmar = st.checkbox("Confirmo que quiero cerrar el mes", key=f"conf_cierre_{datos['mes_actual']}")
        if st.button("Cerrar mes", disabled=not confirmar, use_container_width=True):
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
            if st.form_submit_button("Actualizar", use_container_width=True):
                ok, msg = cambiar_clave(USUARIO, c_act, c_new, c_new2)
                if ok:
                    revocar_otras_sesiones(USUARIO, st.session_state.get("_token_activo"))
                (st.success if ok else st.error)(msg)

    with st.expander("🗑️ Empezar de cero (borrar mis datos)"):
        st.warning("Borra ingresos, deudas, gastos, colchón e histórico de esta cuenta. "
                   "Antes se guarda un respaldo interno por si necesitas recuperarlo.")
        # En un formulario, el texto y el clic llegan juntos (antes el botón estaba deshabilitado
        # hasta que el campo "confirmaba" el texto, y el primer clic se perdía).
        with st.form("form_borrado", clear_on_submit=True):
            conf = st.text_input(f"Escribe tu usuario (**{USUARIO}**) para confirmar")
            if st.form_submit_button("Borrar todo", type="primary", use_container_width=True):
                if conf.strip().lower() != USUARIO:
                    st.error(f"El usuario no coincide. Escribe exactamente: {USUARIO}")
                else:
                    ruta = ruta_datos(USUARIO)
                    actual = leer_json(ruta, None)
                    if actual is not None:
                        escribir_json(ruta.replace(".json", ".respaldo.json"), actual)
                    datos.clear()
                    datos.update(datos_base())
                    guardar()
                    flash("Listo, empezaste de cero.", "🌱")
                    st.rerun()

    st.divider()
    if st.button("🚪 Cerrar sesión", use_container_width=True):
        revocar_token(st.session_state.get("_token_activo"))
        st.session_state.clear()
        st.session_state["_borrar_cookie"] = True
        st.rerun()
