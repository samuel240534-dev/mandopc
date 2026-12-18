# =====================================================================
#  VIGILANTE de Mando PC
#
#  Lo arranca Windows al encender el PC, como "sistema" (tarea programada
#  "Mando PC"), antes de que nadie entre con su contrasena.
#  Abre mando.py en la pantalla que se ve (tambien la de bloqueo y la de
#  contrasena) y lo vuelve a abrir si se cierra o si cambia el usuario.
# =====================================================================
import ctypes
import os
import time
from ctypes import wintypes

CARPETA = os.path.dirname(os.path.abspath(__file__))
PYTHONW = os.path.join(CARPETA, "python", "pythonw.exe")
MANDO = os.path.join(CARPETA, "mando.py")
REGISTRO = os.path.join(CARPETA, "vigilante.log")

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
adv = ctypes.WinDLL("advapi32", use_last_error=True)
H = wintypes.HANDLE

k32.GetCurrentProcess.restype = H
k32.WaitForSingleObject.argtypes = (H, wintypes.DWORD)
k32.TerminateProcess.argtypes = (H, wintypes.UINT)
k32.CloseHandle.argtypes = (H,)
k32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
adv.OpenProcessToken.argtypes = (H, wintypes.DWORD, ctypes.POINTER(H))
adv.DuplicateTokenEx.argtypes = (H, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                 ctypes.POINTER(H))
adv.SetTokenInformation.argtypes = (H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)


class LUID(ctypes.Structure):
    _fields_ = [("bajo", wintypes.DWORD), ("alto", wintypes.LONG)]


class TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("cuenta", wintypes.DWORD), ("luid", LUID), ("atributos", wintypes.DWORD)]


class STARTUPINFO(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", H),
                ("hStdOutput", H), ("hStdError", H)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", H), ("hThread", H),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


def anotar(texto):
    try:
        with open(REGISTRO, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + texto + "\n")
    except OSError:
        pass


def activar_privilegios():
    tok = H()
    adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(tok))
    for nombre in ("SeTcbPrivilege", "SeAssignPrimaryTokenPrivilege", "SeIncreaseQuotaPrivilege"):
        tp = TOKEN_PRIVILEGES(cuenta=1, atributos=2)
        if adv.LookupPrivilegeValueW(None, nombre, ctypes.byref(tp.luid)):
            adv.AdjustTokenPrivileges(tok, False, ctypes.byref(tp), 0, None, None)
    k32.CloseHandle(tok)


def abrir_mando(sesion):
    """Abre mando.py como sistema dentro de la sesion que se ve en la pantalla."""
    tok, dup = H(), H()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0xF01FF, ctypes.byref(tok)):
        raise OSError(ctypes.get_last_error(), "OpenProcessToken")
    try:
        # 0x02000000 = el maximo permitido, 2 = suplantacion, 1 = token principal
        if not adv.DuplicateTokenEx(tok, 0x02000000, None, 2, 1, ctypes.byref(dup)):
            raise OSError(ctypes.get_last_error(), "DuplicateTokenEx")
        s = wintypes.DWORD(sesion)
        if not adv.SetTokenInformation(dup, 12, ctypes.byref(s), 4):  # 12 = TokenSessionId
            raise OSError(ctypes.get_last_error(), "SetTokenInformation")
        si = STARTUPINFO(cb=ctypes.sizeof(STARTUPINFO), lpDesktop="winsta0\\default")
        pi = PROCESS_INFORMATION()
        orden = ctypes.create_unicode_buffer('"%s" -u "%s"' % (PYTHONW, MANDO))
        if not adv.CreateProcessAsUserW(dup, None, orden, None, None, False, 0, None, CARPETA,
                                        ctypes.byref(si), ctypes.byref(pi)):
            raise OSError(ctypes.get_last_error(), "CreateProcessAsUserW")
        k32.CloseHandle(pi.hThread)
        return pi.hProcess
    finally:
        k32.CloseHandle(tok)
        if dup:
            k32.CloseHandle(dup)


# ---------------------------------------------------------------------
#  Actualizaciones: mira en internet (GitHub) si hay una version nueva.
#  actualizar.txt = direccion de la carpeta con version.txt y archivos.txt
#  archivos.txt   = una linea por archivo: "<sha256>  <nombre>"
# ---------------------------------------------------------------------
import hashlib
import urllib.request

ARCHIVO_URL = os.path.join(CARPETA, "actualizar.txt")
ARCHIVO_VERSION = os.path.join(CARPETA, "version.txt")
PERMITIDOS = {"mando.py", "pagina.html", "vigilante.py", "LEEME.txt"}


def _leer(ruta, defecto=""):
    try:
        with open(ruta, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return defecto


def _bajar(url):
    pet = urllib.request.Request(url + "?t=%d" % time.time(), headers={"User-Agent": "MandoPC", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(pet, timeout=30) as r:
        return r.read()


def _fijar_version(base):
    """GitHub guarda copias de los archivos unos minutos y podria dar unos viejos y otros
    nuevos mezclados. Se pide la ultima version exacta (su "commit") y se baja todo de ahi."""
    import json
    import re
    m = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)$", base)
    if not m:
        return base
    try:
        api = "https://api.github.com/repos/%s/%s/commits/%s" % m.groups()
        pet = urllib.request.Request(api, headers={"User-Agent": "MandoPC", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(pet, timeout=30) as r:
            sha = json.loads(r.read().decode())["sha"]
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            return "https://raw.githubusercontent.com/%s/%s/%s" % (m.group(1), m.group(2), sha)
    except Exception:
        pass
    return base


def buscar_actualizacion():
    """Devuelve el conjunto de archivos cambiados (vacio si no hay nada nuevo)."""
    base = _leer(ARCHIVO_URL).rstrip("/")
    if not base.startswith("https://"):
        return set()
    base = _fijar_version(base)
    try:
        remota = int(_bajar(base + "/version.txt").decode().strip())
    except Exception as e:
        anotar("no se pudo mirar si hay version nueva: %s" % (e,))
        return set()
    local = int(_leer(ARCHIVO_VERSION, "0") or 0)
    if remota <= local:
        return set()
    try:
        nuevos = {}
        for linea in _bajar(base + "/archivos.txt").decode().splitlines():
            if not linea.strip():
                continue
            suma, nombre = linea.split(None, 1)
            nombre = nombre.strip()
            if nombre not in PERMITIDOS:
                continue
            datos = _bajar(base + "/" + nombre)
            if hashlib.sha256(datos).hexdigest() != suma.lower():
                raise ValueError("el archivo %s llego mal" % nombre)
            nuevos[nombre] = datos
        if "mando.py" in nuevos:   # comprobar que el programa nuevo no tiene fallos de escritura
            compile(nuevos["mando.py"], "mando.py", "exec")
        if "vigilante.py" in nuevos:
            compile(nuevos["vigilante.py"], "vigilante.py", "exec")
    except Exception as e:
        anotar("actualizacion %d descartada: %s" % (remota, e))
        return set()
    cambiados = set()
    for nombre, datos in nuevos.items():
        ruta = os.path.join(CARPETA, nombre)
        try:
            with open(ruta, "rb") as f:
                if f.read() == datos:
                    continue
        except OSError:
            pass
        with open(ruta + ".nuevo", "wb") as f:
            f.write(datos)
        os.replace(ruta + ".nuevo", ruta)
        cambiados.add(nombre)
    with open(ARCHIVO_VERSION, "w", encoding="utf-8") as f:
        f.write(str(remota))
    anotar("actualizado a la version %d (%s)" % (remota, ", ".join(sorted(cambiados)) or "sin cambios"))
    return cambiados or {"version.txt"}


def main():
    activar_privilegios()
    anotar("vigilante arrancado")
    hijo, sesion_hijo = None, None
    proxima_busqueda = time.time() + 20       # al poco de encender, y luego cada 5 minutos
    while True:
        if time.time() >= proxima_busqueda:
            proxima_busqueda = time.time() + 5 * 60
            cambiados = buscar_actualizacion()
            if "vigilante.py" in cambiados:
                if hijo:
                    k32.TerminateProcess(hijo, 0)
                anotar("reiniciando el vigilante nuevo")
                import subprocess
                subprocess.Popen([PYTHONW, os.path.join(CARPETA, "vigilante.py")], cwd=CARPETA,
                                 creationflags=0x00000008 | 0x00000200)   # aparte, sin ventana
                os._exit(0)
            if cambiados and hijo:
                k32.TerminateProcess(hijo, 0)  # se vuelve a abrir abajo con lo nuevo
                k32.WaitForSingleObject(hijo, 5000)
        sesion = k32.WTSGetActiveConsoleSessionId()
        vivo = bool(hijo) and k32.WaitForSingleObject(hijo, 0) == 0x102
        if sesion != 0xFFFFFFFF and (not vivo or sesion != sesion_hijo):
            if hijo:
                if vivo:
                    k32.TerminateProcess(hijo, 0)
                    k32.WaitForSingleObject(hijo, 5000)
                k32.CloseHandle(hijo)
                hijo = None
            try:
                hijo, sesion_hijo = abrir_mando(sesion), sesion
                anotar("mando abierto en la sesion %d" % sesion)
            except OSError as e:
                anotar("no se pudo abrir el mando: %s" % (e,))
                time.sleep(10)
            time.sleep(3)  # si se cierra enseguida, no reintentar sin parar
        time.sleep(2)


if __name__ == "__main__":
    main()
