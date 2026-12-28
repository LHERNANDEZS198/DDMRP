"""Freno a la fuerza bruta del login: tras LOGIN_MAX_FALLOS claves malas de un mismo usuario dentro de LOGIN_VENTANA_MIN minutos, ese usuario queda
bloqueado LOGIN_BLOQUEO_MIN minutos (responde 429 con el tiempo que falta). Un acierto borra la cuenta. Vive en memoria de este proceso (un reinicio la borra).
Se cuenta por usuario escrito, existan o no, para no revelar cuales existen. El bloqueo de un usuario no impide que otros entren."""
import ipaddress, threading, time
from fastapi import HTTPException
from .config import settings

_lock = threading.Lock()
_fallos: dict[str, list[float]] = {}      # usuario -> momentos de los fallos recientes
_bloqueado: dict[str, float] = {}         # usuario -> hasta cuando (monotonic)
_MAX_USUARIOS = 5000                      # tope de memoria ante un ataque con usuarios inventados


def _clave(usuario: str) -> str:
    return (usuario or "").strip().lower()[:64]


def _espera(msg_seg: float) -> HTTPException:
    minutos = max(1, int(msg_seg // 60) + (1 if msg_seg % 60 else 0))
    return HTTPException(429, f"Demasiados intentos fallidos. Vuelve a intentar en {minutos} min.", headers={"Retry-After": str(int(msg_seg) + 1)})


def revisar(usuario: str) -> None:
    """Llamar ANTES de verificar la clave: si el usuario esta bloqueado, ni se consulta reloj."""
    k, ahora = _clave(usuario), time.monotonic()
    with _lock:
        hasta = _bloqueado.get(k)
        if hasta and hasta > ahora:
            raise _espera(hasta - ahora)
        if hasta:
            _bloqueado.pop(k, None)


def fallo(usuario: str) -> None:
    k, ahora = _clave(usuario), time.monotonic()
    ventana = settings.login_ventana_min * 60
    with _lock:
        if len(_fallos) >= _MAX_USUARIOS and k not in _fallos:      # limpieza de lo vencido; si sigue lleno, se descarta lo mas viejo
            for u in [u for u, v in _fallos.items() if not v or ahora - v[-1] > ventana]:
                _fallos.pop(u, None)
            if len(_fallos) >= _MAX_USUARIOS:
                _fallos.pop(next(iter(_fallos)), None)
        v = [t for t in _fallos.get(k, []) if ahora - t < ventana] + [ahora]
        _fallos[k] = v
        if len(v) >= settings.login_max_fallos:
            _bloqueado[k] = ahora + settings.login_bloqueo_min * 60
            _fallos.pop(k, None)


def acierto(usuario: str) -> None:
    k = _clave(usuario)
    with _lock:
        _fallos.pop(k, None); _bloqueado.pop(k, None)


# ---------------- login del personal: por usuario + IP ----------------
# Antes el bloqueo era solo por usuario: cualquiera en internet, sabiendo una cedula, podia dejar fuera a ese empleado 15 min. Ahora:
#   1) (usuario, IP): LOGIN_MAX_FALLOS claves malas de ese usuario desde esa IP -> solo esa IP queda bloqueada para ese usuario.
#   2) IP publica: LOGIN_MAX_FALLOS_IP fallos con cualquier usuario -> esa IP espera (rocio de claves). Las IP privadas (LAN, VPN: todos
#      los de la VPN llegan como una sola) no entran en este tope.
#   3) usuario global: LOGIN_MAX_FALLOS_USUARIO fallos sumando todas las IPs (ataque repartido) -> se bloquea solo a IPs publicas que
#      no hayan entrado nunca con ese usuario desde que arranco el backend. Quien ya entro desde su IP sigue entrando.
_fallos_ui: dict[tuple[str, str], list[float]] = {}
_bloq_ui: dict[tuple[str, str], float] = {}
_fallos_ip: dict[str, list[float]] = {}
_bloq_ip: dict[str, float] = {}
_fallos_u: dict[str, list[float]] = {}
_bloq_u: dict[str, float] = {}
_conocidas: dict[str, set[str]] = {}
_PROXIES = [ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]   # docker y local: no son el cliente


def _ip_obj(ip: str):
    try:
        return ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return None


def _privada(ip: str) -> bool:
    o = _ip_obj(ip)
    return o is None or o.is_private or o.is_loopback or o.is_link_local     # sin IP conocida: no se limita por IP


def ip_cliente(request) -> str:
    """IP real de quien llama. Detras del nginx, el cliente es la ultima entrada de X-Forwarded-For que no sea un proxy nuestro
    (se lee de derecha a izquierda para que lo que el cliente escriba al principio de la cabecera no lo pueda falsear)."""
    xff = request.headers.get("x-forwarded-for", "")
    for p in reversed([x.strip() for x in xff.split(",") if x.strip()]):
        o = _ip_obj(p)
        if o is not None and not any(o in n for n in _PROXIES):
            return p
    return request.client.host if request.client else ""


def _podar(d: dict, ahora: float, ventana: float) -> None:
    """Tope de memoria ante un ataque con usuarios o IPs inventados."""
    if len(d) < _MAX_USUARIOS:
        return
    for k in [k for k, v in d.items() if not v or ahora - v[-1] > ventana]:
        d.pop(k, None)
    while len(d) >= _MAX_USUARIOS:
        d.pop(next(iter(d)), None)


def _anotar(d: dict, k, ahora: float, ventana: float) -> int:
    _podar(d, ahora, ventana)
    v = [t for t in d.get(k, []) if ahora - t < ventana] + [ahora]
    d[k] = v
    return len(v)


def revisar_login(usuario: str, ip: str) -> None:
    """Antes de verificar la clave: si ese usuario desde esa IP (o esa IP, o ese usuario para una IP desconocida) esta bloqueado, 429."""
    k, ahora, pub = _clave(usuario), time.monotonic(), not _privada(ip)
    with _lock:
        for tabla, llave, aplica in ((_bloq_ui, (k, ip), True), (_bloq_ip, ip, pub),
                                     (_bloq_u, k, pub and ip not in _conocidas.get(k, ()))):
            hasta = tabla.get(llave) if aplica else None
            if hasta and hasta > ahora:
                raise _espera(hasta - ahora)
            if hasta:
                tabla.pop(llave, None)


def fallo_login(usuario: str, ip: str) -> None:
    k, ahora, pub = _clave(usuario), time.monotonic(), not _privada(ip)
    ventana, bloqueo = settings.login_ventana_min * 60, settings.login_bloqueo_min * 60
    with _lock:
        if _anotar(_fallos_ui, (k, ip), ahora, ventana) >= settings.login_max_fallos:
            _bloq_ui[(k, ip)] = ahora + bloqueo
            _fallos_ui.pop((k, ip), None)
        if pub and _anotar(_fallos_ip, ip, ahora, ventana) >= settings.login_max_fallos_ip:
            _bloq_ip[ip] = ahora + bloqueo
            _fallos_ip.pop(ip, None)
        if _anotar(_fallos_u, k, ahora, ventana) >= settings.login_max_fallos_usuario:
            _bloq_u[k] = ahora + bloqueo
            _fallos_u.pop(k, None)


def acierto_login(usuario: str, ip: str) -> None:
    k = _clave(usuario)
    with _lock:
        _fallos_ui.pop((k, ip), None); _bloq_ui.pop((k, ip), None)
        if not _privada(ip):
            if len(_conocidas) >= _MAX_USUARIOS and k not in _conocidas:
                _conocidas.pop(next(iter(_conocidas)), None)
            s = _conocidas.setdefault(k, set())
            if len(s) < 20:
                s.add(ip)


def estado(usuario: str) -> dict:
    """Para el administrador: minutos que le faltan de bloqueo (0 = no esta bloqueado), desde que IPs, y fallos recientes contados."""
    k, ahora = _clave(usuario), time.monotonic()
    ventana = settings.login_ventana_min * 60
    with _lock:
        hasta = _bloqueado.get(k) or 0
        ips, mayor = [], hasta
        for (u, ip), h in _bloq_ui.items():
            if u == k and h > ahora:
                ips.append(ip); mayor = max(mayor, h)
        if _bloq_u.get(k, 0) > ahora:
            ips.append("todas las IP desconocidas"); mayor = max(mayor, _bloq_u[k])
        fallos = max([len([t for t in _fallos.get(k, []) if ahora - t < ventana])]
                     + [len([t for t in v if ahora - t < ventana]) for (u, _), v in _fallos_ui.items() if u == k])
        return {"bloqueado_min": max(0, int((mayor - ahora) // 60) + 1) if mayor > ahora else 0, "fallos": fallos, "ips_bloqueadas": ips}


def desbloquear(usuario: str) -> bool:
    """Quita el bloqueo y los fallos contados de ese usuario (desde cualquier IP). True si estaba bloqueado o tenia fallos."""
    k = _clave(usuario)
    with _lock:
        hubo = _bloqueado.pop(k, None) is not None
        hubo = (_fallos.pop(k, None) is not None) or hubo
        for tabla in (_bloq_ui, _fallos_ui):
            for llave in [x for x in tabla if x[0] == k]:
                tabla.pop(llave, None); hubo = True
        for tabla in (_bloq_u, _fallos_u):
            hubo = (tabla.pop(k, None) is not None) or hubo
        return hubo
