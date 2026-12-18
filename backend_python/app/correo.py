"""Envio de correo desde DDMRP. Copia el esquema del BPM (flowable-node-BPM/node/emailNotifier.js): una fila de configuracion SMTP (host, puerto, seguridad
none | starttls | tls, usuario, clave, remitente) que se edita en la pantalla «Proveedores > Correo», no en el .env. El nombre con el que EHLO se presenta es el dominio del remitente
(igual que el BPM: un nombre de host sin dominio hace que algunos relays respondan 421). Al tercero (proveedor) le llega como «Laboratorios Funat» y no con la direccion tecnica."""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from sqlalchemy import text
from .db import pg

log = logging.getLogger("correo")
TIMEOUT_S = 20

DDL = [
    """CREATE TABLE IF NOT EXISTS ddmrp.email_config (
         id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1), enabled BOOLEAN NOT NULL DEFAULT FALSE, smtp_host TEXT NOT NULL DEFAULT '', smtp_port INT NOT NULL DEFAULT 587,
         smtp_secure TEXT NOT NULL DEFAULT 'starttls', smtp_user TEXT NOT NULL DEFAULT '', smtp_pass TEXT NOT NULL DEFAULT '', from_address TEXT NOT NULL DEFAULT '',
         nombre_remitente TEXT NOT NULL DEFAULT 'Laboratorios Funat', app_url TEXT NOT NULL DEFAULT 'https://ddmrp.funat.com.co:8096')""",
    "INSERT INTO ddmrp.email_config (id) VALUES (1) ON CONFLICT DO NOTHING",
]


def config() -> dict:
    with pg.connect() as c:
        r = c.execute(text("SELECT * FROM ddmrp.email_config WHERE id = 1")).mappings().first()
    return dict(r) if r else {}


def config_publica() -> dict:
    """Lo que ve la pantalla: la clave SMTP nunca sale; solo se dice si hay una guardada."""
    c = config()
    c["tiene_clave"] = bool(c.pop("smtp_pass", ""))
    return c


def guardar_config(d: dict) -> None:
    seg = d.get("smtp_secure", "starttls")
    if seg not in ("none", "starttls", "tls"):
        raise ValueError("La seguridad debe ser none, starttls o tls")
    puerto = int(d.get("smtp_port") or 587)
    if not 1 <= puerto <= 65535:
        raise ValueError("Puerto invalido")
    sets = {"enabled": bool(d.get("enabled")), "smtp_host": str(d.get("smtp_host", "")).strip(), "smtp_port": puerto, "smtp_secure": seg,
            "smtp_user": str(d.get("smtp_user", "")).strip(), "from_address": str(d.get("from_address", "")).strip(),
            "nombre_remitente": str(d.get("nombre_remitente", "")).strip() or "Laboratorios Funat", "app_url": str(d.get("app_url", "")).strip().rstrip("/")}
    if d.get("smtp_pass"):                  # vacio = conservar la que hay
        sets["smtp_pass"] = str(d["smtp_pass"])
    if sets["app_url"] and not sets["app_url"].startswith(("http://", "https://")):
        raise ValueError("La direccion de la aplicacion debe empezar por https://")
    cols = ", ".join(f"{k} = :{k}" for k in sets)
    with pg.begin() as c:
        c.execute(text(f"UPDATE ddmrp.email_config SET {cols} WHERE id = 1"), sets)


def _enviar_smtp(cfg: dict, msg: EmailMessage) -> None:
    dominio = (parseaddr(cfg["from_address"])[1].split("@") + [""])[1] or None
    modo = cfg["smtp_secure"]
    if modo == "tls":
        s = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], local_hostname=dominio, timeout=TIMEOUT_S, context=ssl.create_default_context())
    else:
        s = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], local_hostname=dominio, timeout=TIMEOUT_S)
    try:
        s.ehlo()
        if modo == "starttls":
            s.starttls(context=ssl.create_default_context()); s.ehlo()
        if cfg["smtp_user"]:
            s.login(cfg["smtp_user"], cfg["smtp_pass"])
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except Exception:       # noqa: BLE001
            pass


def enviar(para: str, asunto: str, html: str, texto: str) -> tuple[bool, str]:
    """(ok, detalle). Nunca lanza: el que llama decide que hacer si no salio. No se reintenta aqui: un correo de clave que llega dos veces confunde mas que uno que no llega."""
    cfg = config()
    if not cfg.get("enabled") or not cfg.get("smtp_host") or not cfg.get("from_address"):
        return False, "El correo no esta configurado o esta apagado (Proveedores > Correo)"
    para = (para or "").strip()
    if "@" not in para or any(ch in para for ch in "\r\n,;"):
        return False, "Correo de destino invalido"
    msg = EmailMessage()
    msg["Subject"] = asunto.replace("\r", " ").replace("\n", " ")
    msg["From"] = formataddr((cfg["nombre_remitente"], parseaddr(cfg["from_address"])[1] or cfg["from_address"]))
    msg["To"] = para
    msg.set_content(texto)
    msg.add_alternative(html, subtype="html")
    try:
        _enviar_smtp(cfg, msg)
        return True, "enviado"
    except Exception as e:      # noqa: BLE001
        log.warning("Correo a %s no enviado: %s: %s", para, type(e).__name__, str(e)[:200])
        return False, f"{type(e).__name__}: {str(e)[:160]}"
