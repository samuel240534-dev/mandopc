# =====================================================================
#  MANDO PC - Controla el ordenador desde el movil
#
#  Lo abre el vigilante (vigilante.py) al encender el PC, sin ventana.
#  La app Mando PC del movil lo encuentra sola en el mismo Wi-Fi
#  (o por Bluetooth). No necesita instalar nada aparte de Python.
# =====================================================================
import base64
import ctypes
import hashlib
import ipaddress
import gzip
import http.client
import struct
import subprocess
import time
import json
import os
import secrets
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PUERTO = 8765
CARPETA = os.path.dirname(os.path.abspath(__file__))
ARCHIVO_CLAVE = os.path.join(CARPETA, "clave.txt")
EN_WINDOWS = sys.platform == "win32"


# ---------------------------------------------------------------------
#  Control de raton y teclado (API de Windows, sin librerias extra)
# ---------------------------------------------------------------------
if EN_WINDOWS:
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT

    def mover_relativo(dx, dy):
        """Mueve el puntero exactamente dx, dy pixeles (sin la aceleracion de Windows).
        Se envia como movimiento real del raton, asi funciona tambien al arrastrar
        o seleccionar texto."""
        p = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        tx = min(max(p.x + dx, vx), vx + vw - 1)
        ty = min(max(p.y + dy, vy), vy + vh - 1)
        nx = round((tx - vx) * 65535 / max(vw - 1, 1))
        ny = round((ty - vy) * 65535 / max(vh - 1, 1))
        _enviar(_raton(0x8000 | 0x4000 | 0x1, nx, ny))  # ABSOLUTO | ESCRITORIO VIRTUAL | MOVER

    def _enviar(*entradas):
        arr = (INPUT * len(entradas))(*entradas)
        user32.SendInput(len(entradas), arr, ctypes.sizeof(INPUT))

    def _raton(flags, dx=0, dy=0, data=0):
        i = INPUT(type=0)
        i.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
        return i

    def _tecla(vk=0, scan=0, flags=0):
        i = INPUT(type=1)
        i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
        return i

    def bloquear_pc():
        user32.LockWorkStation()

    # ---- Captura de pantalla (GDI) ----
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # tamano real de la pantalla
    except Exception:
        user32.SetProcessDPIAware()

    gdi32 = ctypes.WinDLL("gdi32")
    H = ctypes.c_void_p
    user32.GetDC.argtypes, user32.GetDC.restype = (H,), H
    user32.ReleaseDC.argtypes = (H, H)
    user32.DrawIconEx.argtypes = (H, ctypes.c_int, ctypes.c_int, H, ctypes.c_int,
                                  ctypes.c_int, wintypes.UINT, H, wintypes.UINT)
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = (H,), H
    gdi32.CreateCompatibleBitmap.argtypes = (H, ctypes.c_int, ctypes.c_int)
    gdi32.CreateCompatibleBitmap.restype = H
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = (H, H), H
    gdi32.DeleteObject.argtypes = (H,)
    gdi32.DeleteDC.argtypes = (H,)
    gdi32.SetStretchBltMode.argtypes = (H, ctypes.c_int)
    gdi32.SetBrushOrgEx.argtypes = (H, ctypes.c_int, ctypes.c_int, H)
    gdi32.StretchBlt.argtypes = (H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 wintypes.DWORD)
    gdi32.GetDIBits.argtypes = (H, H, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.UINT)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hCursor", H), ("ptScreenPos", wintypes.POINT)]

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD),
                    ("yHotspot", wintypes.DWORD), ("hbmMask", H), ("hbmColor", H)]

    def tamano_pantalla():
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    gdi32.BitBlt.argtypes = (H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             H, ctypes.c_int, ctypes.c_int, wintypes.DWORD)
    gdi32.CreateDIBSection.argtypes = (H, ctypes.c_void_p, wintypes.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), H, wintypes.DWORD)
    gdi32.CreateDIBSection.restype = H
    _memcmp = ctypes.cdll.msvcrt.memcmp
    _memcmp.argtypes, _memcmp.restype = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t), ctypes.c_int

    # Captura con memoria reutilizada (antes se creaba y se borraba todo en cada imagen):
    #  1) se copia la pantalla tal cual (barato) y se compara con la anterior;
    #  2) solo si algo ha cambiado se reduce al tamano del movil (lo que mas gasta).
    _cap = {"tam": None, "lienzos": [], "turno": 0, "version": 0, "red": {}, "uso": 0.0}
    _cap_cerrojo = threading.Lock()

    def _lienzo(w, h):
        bmi = BITMAPINFOHEADER(biSize=40, biWidth=w, biHeight=-h, biPlanes=1, biBitCount=24)
        p = ctypes.c_void_p()
        pantalla = user32.GetDC(None)
        bm = gdi32.CreateDIBSection(pantalla, ctypes.byref(bmi), 0, ctypes.byref(p), None, 0)
        dc = gdi32.CreateCompatibleDC(pantalla)
        user32.ReleaseDC(None, pantalla)
        if not bm or not dc or not p.value:
            if bm:
                gdi32.DeleteObject(bm)
            if dc:
                gdi32.DeleteDC(dc)
            raise OSError("no hay memoria para la captura")
        return {"dc": dc, "bm": bm, "antes": gdi32.SelectObject(dc, bm), "p": p.value,
                "paso": (w * 3 + 3) & ~3}

    def _soltar_lienzos():
        for l in _cap["lienzos"] + [r[0] for r in _cap["red"].values()]:
            gdi32.SelectObject(l["dc"], l["antes"])
            gdi32.DeleteObject(l["bm"])
            gdi32.DeleteDC(l["dc"])
        _cap.update(tam=None, lienzos=[], red={})

    def soltar_captura(despues_de=60):
        """Cuando nadie mira la pantalla un rato, devolver esa memoria al PC."""
        with _cap_cerrojo:
            if _cap["tam"] and time.time() - _cap["uso"] > despues_de:
                _soltar_lienzos()

    def capturar(ancho):
        """Devuelve (ancho, alto, pixeles BGR de arriba a abajo).
        Si la pantalla no ha cambiado devuelve el mismo objeto que la vez anterior."""
        seguir_escritorio()
        with _cap_cerrojo:
            _cap["uso"] = time.time()
            sw, sh = tamano_pantalla()
            if _cap["tam"] != (sw, sh):
                _soltar_lienzos()
                _cap["lienzos"] = [_lienzo(sw, sh), _lienzo(sw, sh)]
                _cap["tam"] = (sw, sh)
                _cap["version"] += 1
            actual = _cap["lienzos"][_cap["turno"]]
            nuevo = _cap["lienzos"][1 - _cap["turno"]]
            pantalla = user32.GetDC(None)
            gdi32.BitBlt(nuevo["dc"], 0, 0, sw, sh, pantalla, 0, 0, 0x00CC0020)
            user32.ReleaseDC(None, pantalla)
            gdi32.GdiFlush()
            if _memcmp(nuevo["p"], actual["p"], nuevo["paso"] * sh) != 0:
                _cap["turno"] = 1 - _cap["turno"]
                _cap["version"] += 1
                actual = nuevo
            w = max(4, min(ancho, sw) // 4 * 4)
            h = max(1, round(sh * w / sw))
            r = _cap["red"].get(w)
            if r and r[1] == _cap["version"]:
                return w, h, r[2]
            if not r and len(_cap["red"]) >= 3:          # tamanos que ya no se usan
                for l, _, _ in _cap["red"].values():
                    gdi32.SelectObject(l["dc"], l["antes"])
                    gdi32.DeleteObject(l["bm"])
                    gdi32.DeleteDC(l["dc"])
                _cap["red"] = {}
            l = r[0] if r else _lienzo(w, h)
            gdi32.SetStretchBltMode(l["dc"], 4)  # HALFTONE: reduce con buena calidad
            gdi32.SetBrushOrgEx(l["dc"], 0, 0, None)
            gdi32.StretchBlt(l["dc"], 0, 0, w, h, actual["dc"], 0, 0, sw, sh, 0x00CC0020)
            gdi32.GdiFlush()
            datos = ctypes.string_at(l["p"], w * 3 * h)
            _cap["red"][w] = (l, _cap["version"], datos)
            return w, h, datos

    user32.LoadCursorW.argtypes, user32.LoadCursorW.restype = (H, ctypes.c_void_p), H
    CURSOR_TEXTO = user32.LoadCursorW(None, ctypes.c_void_p(32513))  # el cursor en forma de "I"

    user32.GetIconInfo.argtypes = (H, ctypes.c_void_p)

    class BITMAP(ctypes.Structure):
        _fields_ = [("tipo", wintypes.LONG), ("ancho", wintypes.LONG), ("alto", wintypes.LONG),
                    ("bytesFila", wintypes.LONG), ("planos", wintypes.WORD),
                    ("bits", wintypes.WORD), ("datos", ctypes.c_void_p)]

    gdi32.GetObjectW.argtypes = (H, ctypes.c_int, ctypes.c_void_p)
    _tam_cursor = {}

    def tam_cursor(h):
        """Alto en pixeles del puntero de Windows (cambia con la escala y Accesibilidad)."""
        if not h:
            return 32
        if h not in _tam_cursor:
            alto = 32
            ii = ICONINFO()
            if user32.GetIconInfo(h, ctypes.byref(ii)):
                bm = BITMAP()
                if ii.hbmColor and gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(BITMAP), ctypes.byref(bm)):
                    alto = bm.alto
                elif ii.hbmMask and gdi32.GetObjectW(ii.hbmMask, ctypes.sizeof(BITMAP), ctypes.byref(bm)):
                    alto = bm.alto // 2          # sin color: la mascara mide el doble
                for b in (ii.hbmColor, ii.hbmMask):
                    if b:
                        gdi32.DeleteObject(b)
            _tam_cursor[h] = max(16, min(alto, 512))
        return _tam_cursor[h]

    def pos_cursor():
        """Posicion del puntero, tamano de la pantalla, si esta sobre texto (1/0) y tamano del puntero."""
        seguir_escritorio()
        ci = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
        user32.GetCursorInfo(ctypes.byref(ci))
        sw, sh = tamano_pantalla()
        texto = 1 if ci.hCursor and ci.hCursor == CURSOR_TEXTO else 0
        return [ci.ptScreenPos.x, ci.ptScreenPos.y, sw, sh, texto, tam_cursor(ci.hCursor)]

    # ---- Programas abiertos (para cambiar a ellos desde el movil) ----
    kernel32 = ctypes.WinDLL("kernel32")
    version = ctypes.WinDLL("version")
    dwmapi = ctypes.WinDLL("dwmapi")
    user32.GetWindowTextW.argtypes = (H, ctypes.c_wchar_p, ctypes.c_int)
    user32.GetWindowTextLengthW.argtypes = (H,)
    user32.IsWindowVisible.argtypes = (H,)
    user32.IsIconic.argtypes = (H,)
    user32.GetWindow.argtypes, user32.GetWindow.restype = (H, wintypes.UINT), H
    user32.GetWindowLongW.argtypes = (H, ctypes.c_int)
    user32.GetForegroundWindow.restype = H
    user32.GetWindowThreadProcessId.argtypes = (H, ctypes.POINTER(wintypes.DWORD))
    user32.SetForegroundWindow.argtypes = (H,)
    user32.ShowWindow.argtypes = (H, ctypes.c_int)
    user32.IsWindow.argtypes = (H,)
    kernel32.OpenProcess.restype = H
    kernel32.CloseHandle.argtypes = (H,)
    kernel32.QueryFullProcessImageNameW.argtypes = (H, wintypes.DWORD, ctypes.c_wchar_p,
                                                    ctypes.POINTER(wintypes.DWORD))
    dwmapi.DwmGetWindowAttribute.argtypes = (H, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, H, H)
    user32.EnumWindows.argtypes = (ENUM_PROC, H)
    version.GetFileVersionInfoSizeW.argtypes = (ctypes.c_wchar_p, ctypes.c_void_p)
    version.GetFileVersionInfoW.argtypes = (ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
    version.VerQueryValueW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT))
    # ---- Seguir a la pantalla que se ve (escritorio normal, bloqueo, contrasena) ----
    # Cuando el mando corre como "sistema" puede entrar tambien en la pantalla de
    # bloqueo de Windows. Cada hilo se cambia al escritorio que se esta viendo ahora.
    user32.OpenInputDesktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    user32.OpenInputDesktop.restype = H
    user32.GetThreadDesktop.argtypes, user32.GetThreadDesktop.restype = (wintypes.DWORD,), H
    user32.SetThreadDesktop.argtypes = (H,)
    user32.CloseDesktop.argtypes = (H,)
    user32.GetUserObjectInformationW.argtypes = (H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD))
    _hilo = threading.local()

    def _nombre_escritorio(h):
        buf = ctypes.create_unicode_buffer(256)
        n = wintypes.DWORD()
        user32.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n))
        return buf.value.lower()

    def seguir_escritorio():
        ahora = time.monotonic()
        if ahora - getattr(_hilo, "visto", 0.0) < 0.3:       # no hace falta mirarlo 60 veces por segundo
            return
        _hilo.visto = ahora
        nuevo = user32.OpenInputDesktop(0, False, 0x10000000)  # sin permiso (usuario normal) no hace nada
        if not nuevo:
            return
        actual = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if _nombre_escritorio(nuevo) != _nombre_escritorio(actual) and user32.SetThreadDesktop(nuevo):
            viejo, _hilo.h = getattr(_hilo, "h", None), nuevo
            if viejo:
                user32.CloseDesktop(viejo)
        else:
            user32.CloseDesktop(nuevo)

    _nombres = {}
    IGNORAR = {"applicationframehost.exe", "textinputhost.exe", "shellexperiencehost.exe",
               "searchhost.exe", "startmenuexperiencehost.exe", "python.exe", "pythonw.exe",
               "py.exe", "cmd.exe", "windowsterminal.exe", "conhost.exe", "lockapp.exe"}

    def _ruta_proceso(hwnd):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        hp = kernel32.OpenProcess(0x1000, False, pid.value)
        if not hp:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        ok = kernel32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n))
        kernel32.CloseHandle(hp)
        return buf.value if ok else ""

    def _nombre_programa(ruta):
        """Nombre bonito del programa ("Google Chrome", "Spotify"...)."""
        if ruta in _nombres:
            return _nombres[ruta]
        nombre = os.path.splitext(os.path.basename(ruta))[0].capitalize()
        try:
            tam = version.GetFileVersionInfoSizeW(ruta, None)
            if tam:
                datos = ctypes.create_string_buffer(tam)
                version.GetFileVersionInfoW(ruta, 0, tam, datos)
                p, n = ctypes.c_void_p(), wintypes.UINT()
                if version.VerQueryValueW(datos, "\\VarFileInfo\\Translation",
                                          ctypes.byref(p), ctypes.byref(n)) and n.value >= 4:
                    idioma, pagina = ctypes.cast(p, ctypes.POINTER(wintypes.WORD * 2)).contents
                    clave_txt = "\\StringFileInfo\\%04x%04x\\FileDescription" % (idioma, pagina)
                    if version.VerQueryValueW(datos, clave_txt, ctypes.byref(p), ctypes.byref(n)) and n.value > 1:
                        desc = ctypes.wstring_at(p, n.value - 1).strip()
                        if desc and len(desc) < 40:
                            nombre = desc
        except Exception:
            pass
        _nombres[ruta] = nombre
        return nombre

    def programas_recientes(cuantos=2):
        """Los ultimos programas usados (sin contar el que esta delante)."""
        ventanas = []

        def mirar(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
                return True
            if user32.GetWindow(hwnd, 4):                       # tiene ventana "duena"
                return True
            if user32.GetWindowLongW(hwnd, -20) & 0x80:         # ventana de herramientas
                return True
            oculta = ctypes.c_int(0)
            dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(oculta), 4)
            if oculta.value:
                return True
            ventanas.append(hwnd)
            return True

        user32.EnumWindows(ENUM_PROC(mirar), None)                 # de delante hacia atras
        delante = user32.GetForegroundWindow()
        vistos, lista = set(), []
        for hwnd in ventanas:
            ruta = _ruta_proceso(hwnd)
            exe = os.path.basename(ruta).lower()
            if not ruta or exe in IGNORAR:
                continue
            titulo = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, titulo, 256)
            if titulo.value == "Program Manager":
                continue
            if exe in vistos:
                continue
            vistos.add(exe)
            if hwnd == delante:
                continue
            lista.append({"id": hwnd, "nombre": _nombre_programa(ruta)})
            if len(lista) >= cuantos:
                break
        return lista

    def activar_ventana(hwnd):
        if not user32.IsWindow(hwnd):
            return
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)                          # restaurar si estaba minimizada
        # Truco: pulsar Alt permite a Windows traer la ventana al frente
        _enviar(_tecla(0x12), _tecla(0x12, 0, TECLA_SUELTA))
        user32.SetForegroundWindow(hwnd)

    user32.GetClassNameW.argtypes = (H, ctypes.c_wchar_p, ctypes.c_int)
    _discord = {"silenciado": False, "sordo": False, "pid": 0}

    def ventana_discord():
        """La ventana principal de Discord (aunque este minimizada o en la bandeja)."""
        candidatas = []

        def mirar(hwnd, _):
            if user32.GetWindowTextLengthW(hwnd) == 0 or user32.GetWindow(hwnd, 4):
                return True
            clase = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, clase, 64)
            if clase.value != "Chrome_WidgetWin_1":
                return True
            if os.path.basename(_ruta_proceso(hwnd)).lower() not in ("discord.exe", "discordptb.exe", "discordcanary.exe"):
                return True
            candidatas.append(hwnd)
            return True

        user32.EnumWindows(ENUM_PROC(mirar), None)
        candidatas.sort(key=lambda h: not user32.IsWindowVisible(h))   # mejor una visible
        return candidatas[0] if candidatas else None

    # ---- Discord: leer y cambiar el micro de verdad (UI Automation) ----
    # Un PowerShell se queda abierto y toca los botones "Silenciar" y "Ensordecer"
    # de Discord sin traerlo delante. Si no puede, se usan los atajos de teclado.
    _DISCORD_PS = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Namespace MandoPC -Name U -MemberDefinition '[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h); [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);'
$A = [Windows.Automation.AutomationElement]
$TP = [Windows.Automation.TogglePattern]::Pattern
$cache = @{ h = 0; mic = $null; sordo = $null }
$sabido = @{ h = 0; mic = $false; sordo = $false }
$NM = '^(Silenciar|Mute|Unmute|Activar micr.*|Desactivar silencio)$'
$NS = '^(Ensordecer|Deafen|Undeafen|Dejar de ensordecer|Desensordecer)$'

function Buscar($h) {
    $root = $A::FromHandle([IntPtr]$h)
    $cond = New-Object Windows.Automation.PropertyCondition($A::ControlTypeProperty, [Windows.Automation.ControlType]::Button)
    for ($i = 0; $i -lt 4; $i++) {
        # La primera vez que se pregunta, Discord (Chromium) aun no ha construido su arbol: esperar
        $bs = $root.FindAll([Windows.Automation.TreeScope]::Descendants, $cond)
        $clase = @(); $mic = $null; $sor = $null
        foreach ($b in $bs) {
            $c = $b.Current.ClassName; $n = $b.Current.Name
            if ($c -like '*audioButtonWithMenu*') { $clase += $b }
            if (-not $mic -and $n -match $NM) { $mic = $b }
            if (-not $sor -and $n -match $NS) { $sor = $b }
        }
        if ($clase.Count -ge 2) { $mic = $clase[0]; $sor = $clase[1] }
        if ($mic -and $sor) { $cache.h = $h; $cache.mic = $mic; $cache.sordo = $sor; return $true }
        Start-Sleep -Milliseconds 700
    }
    return $false
}
function Vivo { try { $null = $cache.mic.Current.Name; $null = $cache.sordo.Current.Name; return $true } catch { return $false } }
function Leer($el) { return ($el.GetCurrentPattern($TP).Current.ToggleState -eq [Windows.Automation.ToggleState]::On) }
function Salir($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress)); [Console]::Out.Flush() }

$padre = __PADRE__
$quieto = [Diagnostics.Stopwatch]::StartNew()
$lector = New-Object IO.StreamReader([Console]::OpenStandardInput())
while ($true) {
    $tarea = $lector.ReadLineAsync()
    while (-not $tarea.Wait(5000)) {
        # Nadie lo usa en 3 minutos, o el mando se ha cerrado: cerrarse para no gastar memoria
        if ($quieto.Elapsed.TotalSeconds -gt 180 -or -not (Get-Process -Id $padre -ErrorAction SilentlyContinue)) { exit }
    }
    $linea = $tarea.Result
    if ($null -eq $linea) { exit }
    $quieto.Restart()
    if ($linea.StartsWith('foco')) {
        # Tras un clic del movil: si lo que tiene el foco es un sitio para escribir (cuadro de texto, buscador...)
        try {
            $si = $false; $t = ''
            Start-Sleep -Milliseconds 100            # que el programa mueva el foco al sitio del clic
            for ($i = 0; $i -lt 3 -and -not $si; $i++) {
                if ($i) { Start-Sleep -Milliseconds 80 }
                $f = $A::FocusedElement
                if ($null -eq $f) { continue }
                $ct = $f.Current.ControlType; $t = $ct.ProgrammaticName
                $vp = $null
                try { $vp = $f.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern) } catch { }
                if ($ct -eq [Windows.Automation.ControlType]::Edit) { $si = ($null -eq $vp) -or (-not $vp.Current.IsReadOnly) }
                elseif ($ct -eq [Windows.Automation.ControlType]::ComboBox -or $ct -eq [Windows.Automation.ControlType]::Document) {
                    $si = ($null -ne $vp) -and (-not $vp.Current.IsReadOnly)
                }
            }
            Salir @{ ok = $true; escribe = [bool]$si; tipo = $t }
        } catch { Salir @{ ok = $false; error = "$_" } }
        continue
    }
    try {
        $cmd, $hs = $linea.Split(' ')
        $h = [int64]$hs
        if ($cache.h -ne $h -or -not (Vivo)) {
            if (-not (Buscar $h)) { Salir @{ ok = $false; error = 'botones no encontrados' }; continue }
        }
        # Minimizado o en la bandeja, Discord no actualiza lo que se lee: entonces se lleva la cuenta
        $fiable = [MandoPC.U]::IsWindowVisible([IntPtr]$h) -and -not [MandoPC.U]::IsIconic([IntPtr]$h)
        if ($fiable -or $sabido.h -ne $h) { $sabido.h = $h; $sabido.mic = Leer $cache.mic; $sabido.sordo = Leer $cache.sordo }
        if ($cmd -eq 'micro' -or $cmd -eq 'sordo') {
            $el = if ($cmd -eq 'micro') { $cache.mic } else { $cache.sordo }
            $antes = Leer $el
            $el.GetCurrentPattern($TP).Toggle()
            if ($fiable) {
                $sw = [Diagnostics.Stopwatch]::StartNew()
                while ($sw.ElapsedMilliseconds -lt 1500 -and (Leer $el) -eq $antes) { Start-Sleep -Milliseconds 40 }
                Start-Sleep -Milliseconds 60
                $sabido.mic = Leer $cache.mic; $sabido.sordo = Leer $cache.sordo
            } elseif ($cmd -eq 'micro') {
                if ($sabido.sordo) { $sabido.sordo = $false; $sabido.mic = $false } else { $sabido.mic = -not $sabido.mic }
            } else {
                $sabido.sordo = -not $sabido.sordo
            }
        }
        Salir @{ ok = $true; silenciado = [bool]($sabido.mic -or $sabido.sordo); sordo = [bool]$sabido.sordo; fiable = [bool]$fiable }
    } catch {
        $cache.h = 0
        Salir @{ ok = $false; error = "$_" }
    }
}
'''
    _uia = {"p": None, "cola": None}
    _uia_cerrojo = threading.Lock()

    def _discord_uia(cmd, espera=12):
        import queue
        h = 0 if cmd == "foco" else ventana_discord()
        if h is None or (not h and cmd != "foco"):
            return None
        with _uia_cerrojo:
            for _ in range(2):
                p = _uia["p"]
                if p is None or p.poll() is not None:
                    try:
                        cod = base64.b64encode(_DISCORD_PS.replace("__PADRE__", str(os.getpid())).encode("utf-16-le")).decode()
                        p = subprocess.Popen(
                            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-EncodedCommand", cod],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=0x08000000, text=True, encoding="utf-8", errors="replace")
                    except OSError:
                        return None
                    cola = queue.Queue()

                    def leer(pp=p, cc=cola):
                        for linea in pp.stdout:
                            cc.put(linea)
                        cc.put(None)
                    threading.Thread(target=leer, daemon=True).start()
                    _uia.update(p=p, cola=cola)
                try:
                    p.stdin.write("%s %d\n" % (cmd, h))
                    p.stdin.flush()
                    linea = _uia["cola"].get(timeout=espera)
                    if linea is None:
                        raise OSError
                    return json.loads(linea)
                except Exception:
                    try:
                        p.kill()
                    except OSError:
                        pass
                    _uia["p"] = None
            return None

    def _apuntar(r):
        _discord.update(silenciado=bool(r.get("silenciado")), sordo=bool(r.get("sordo")))
        return {"ok": True, "silenciado": _discord["silenciado"] or _discord["sordo"], "sordo": _discord["sordo"]}

    def silenciar_discord():
        r = _discord_uia("micro")
        if r and r.get("ok"):
            return _apuntar(r)
        return _silenciar_con_tecla()

    def ensordecer_discord():
        r = _discord_uia("sordo")
        if r and r.get("ok"):
            return _apuntar(r)
        return _ensordecer_con_tecla()

    def estado_discord():
        r = _discord_uia("estado")
        if r and r.get("ok"):
            return _apuntar(r)
        return {"ok": True, "silenciado": _discord["silenciado"] or _discord["sordo"], "sordo": _discord["sordo"]}

    def _silenciar_con_tecla():
        """Ctrl+Shift+M en Discord: silenciar / activar el micro."""
        r = _tecla_discord(["ctrl", "shift", "m"])
        if r is None:
            return {"ok": False, "error": "Discord no está abierto"}
        if _discord["sordo"]:                               # con el sonido quitado, esto lo devuelve todo
            _discord.update(sordo=False, silenciado=False)
        else:
            _discord["silenciado"] = not _discord["silenciado"]
        return {"ok": True, "silenciado": _discord["silenciado"] or _discord["sordo"], "sordo": _discord["sordo"]}

    def _ensordecer_con_tecla():
        """Ctrl+Shift+D en Discord: no oyes a nadie y nadie te oye."""
        r = _tecla_discord(["ctrl", "shift", "d"])
        if r is None:
            return {"ok": False, "error": "Discord no está abierto"}
        _discord["sordo"] = not _discord["sordo"]
        return {"ok": True, "silenciado": _discord["silenciado"] or _discord["sordo"], "sordo": _discord["sordo"]}

    def _tecla_discord(teclas):
        """Pulsa un atajo dentro de Discord y vuelve a lo que habia delante."""
        h = ventana_discord()
        if not h:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value != _discord["pid"]:                    # Discord se ha vuelto a abrir: empieza sin silenciar
            _discord.update(pid=pid.value, silenciado=False, sordo=False)
        antes = user32.GetForegroundWindow()
        estaba_oculta = not user32.IsWindowVisible(h)
        estaba_min = bool(user32.IsIconic(h))
        if h != antes:
            if estaba_oculta:
                user32.ShowWindow(h, 5)
            activar_ventana(h)
            time.sleep(0.25)
        pulsar_combinacion(teclas)
        if h != antes:
            time.sleep(0.15)
            if estaba_oculta:
                user32.ShowWindow(h, 0)                      # volver a la bandeja
            elif estaba_min:
                user32.ShowWindow(h, 6)                      # volver a minimizar
            if antes and user32.IsWindow(antes):
                activar_ventana(antes)
        return True

    def discord_abierto():
        return ventana_discord() is not None

    # ---- Volumen del PC (Core Audio de Windows por COM, sin instalar nada) ----
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    ole32.CoCreateInstance.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)

    class _GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    def _guid_de(t):
        t = t.replace("-", "")
        return _GUID(int(t[:8], 16), int(t[8:12], 16), int(t[12:16], 16),
                     (ctypes.c_ubyte * 8)(*bytes.fromhex(t[16:])))

    _CLSID_ENUM = _guid_de("BCDE0395-E52F-467C-8E3D-C4579291692E")
    _IID_ENUM = _guid_de("A95664D2-9614-4F35-A746-DE8DB63617E6")
    _IID_VOL = _guid_de("5CDF2C82-841E-4546-9722-0CF74078229A")

    def _metodo(obj, i, restype, *args):
        vtabla = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *args)(vtabla[i])

    def _soltar(obj):
        if obj:
            _metodo(obj, 2, wintypes.ULONG)(obj)

    def _con_volumen(hacer):
        """Abre el control de volumen de los altavoces de ahora y llama a hacer(vol)."""
        ole32.CoInitializeEx(None, 0)
        enum, disp, vol = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            if ole32.CoCreateInstance(ctypes.byref(_CLSID_ENUM), None, 23, ctypes.byref(_IID_ENUM), ctypes.byref(enum)):
                return None
            if _metodo(enum, 4, ctypes.HRESULT, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(enum, 0, 1, ctypes.byref(disp)):
                return None
            _metodo(disp, 3, ctypes.HRESULT, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)(
                disp, ctypes.byref(_IID_VOL), 23, None, ctypes.byref(vol))
            return hacer(vol)
        except OSError:
            return None
        finally:
            for o in (vol, disp, enum):
                _soltar(o)

    def _leer_vol(vol):
        nivel, mudo = ctypes.c_float(), wintypes.BOOL()
        _metodo(vol, 9, ctypes.HRESULT, ctypes.c_void_p)(vol, ctypes.byref(nivel))
        _metodo(vol, 15, ctypes.HRESULT, ctypes.c_void_p)(vol, ctypes.byref(mudo))
        return {"ok": True, "nivel": round(nivel.value * 100), "mudo": bool(mudo.value)}

    def volumen():
        return _con_volumen(_leer_vol) or {"ok": False, "error": "No se pudo leer el volumen"}

    def poner_volumen(nivel):
        def hacer(vol):
            _metodo(vol, 7, ctypes.HRESULT, ctypes.c_float, ctypes.c_void_p)(vol, max(0, min(100, nivel)) / 100, None)
            if nivel > 0:
                _metodo(vol, 14, ctypes.HRESULT, wintypes.BOOL, ctypes.c_void_p)(vol, False, None)
            return _leer_vol(vol)
        return _con_volumen(hacer) or {"ok": False, "error": "No se pudo cambiar el volumen"}

    def silenciar_pc():
        def hacer(vol):
            antes = _leer_vol(vol)["mudo"]
            _metodo(vol, 14, ctypes.HRESULT, wintypes.BOOL, ctypes.c_void_p)(vol, not antes, None)
            return _leer_vol(vol)
        r = _con_volumen(hacer)
        if r:
            return r
        pulsar_combinacion(["silencio"])                     # plan B: tecla multimedia de silencio
        return {"ok": True, "nivel": None, "mudo": None}

    def ir_a(fx, fy):
        """Mueve el puntero a una posicion de la pantalla (0..1)."""
        x = int(min(max(fx, 0.0), 1.0) * 65535)
        y = int(min(max(fy, 0.0), 1.0) * 65535)
        _enviar(_raton(0x8000 | 0x1, x, y))
else:
    # Modo prueba (en otro sistema solo muestra lo que haria)
    def seguir_escritorio():
        pass

    def _enviar(*entradas):
        print("  [prueba]", entradas)

    def _raton(flags, dx=0, dy=0, data=0):
        return ("raton", flags, dx, dy, data)

    _sim = [640, 360]

    def mover_relativo(dx, dy):
        _sim[0] = min(max(_sim[0] + dx, 0), 1279)
        _sim[1] = min(max(_sim[1] + dy, 0), 719)

    def pos_cursor():
        return [_sim[0], _sim[1], 1280, 720, 0]

    def _tecla(vk=0, scan=0, flags=0):
        return ("tecla", vk, scan, flags)

    def bloquear_pc():
        print("  [prueba] bloquear")

    def capturar(ancho):
        w = max(4, min(ancho, 1920) // 4 * 4)
        h = w * 9 // 16
        fila = bytes((x * 255 // w) for x in range(w) for _ in range(3))
        return w, h, fila * h

    def ir_a(fx, fy):
        _sim[0], _sim[1] = int(fx * 1279), int(fy * 719)

    _progs = [{"id": 2, "nombre": "Spotify"}, {"id": 3, "nombre": "Google Chrome"}]

    def programas_recientes(cuantos=2):
        return _progs[:cuantos]

    def activar_ventana(hwnd):
        print("  [prueba] activar", hwnd)

    _discord = {"silenciado": False, "sordo": False}

    def estado_discord():
        return {"ok": True, "silenciado": _discord["silenciado"] or _discord["sordo"], "sordo": _discord["sordo"]}

    def silenciar_discord():
        if _discord["sordo"]:
            _discord.update(sordo=False, silenciado=False)
        else:
            _discord["silenciado"] = not _discord["silenciado"]
        print("  [prueba] Discord:", _discord)
        return estado_discord()

    def ensordecer_discord():
        _discord["sordo"] = not _discord["sordo"]
        print("  [prueba] Discord:", _discord)
        return estado_discord()

    _vol = {"nivel": 40, "mudo": False}

    def volumen():
        return dict(ok=True, **_vol)

    def poner_volumen(nivel):
        _vol["nivel"] = max(0, min(100, nivel))
        if nivel > 0:
            _vol["mudo"] = False
        print("  [prueba] volumen", _vol)
        return volumen()

    def silenciar_pc():
        _vol["mudo"] = not _vol["mudo"]
        print("  [prueba] volumen", _vol)
        return volumen()

    def discord_abierto():
        return True

MOVER, IZQ_ABAJO, IZQ_ARRIBA, DER_ABAJO, DER_ARRIBA, RUEDA = 0x1, 0x2, 0x4, 0x8, 0x10, 0x800
TECLA_EXTENDIDA, TECLA_SUELTA, TECLA_UNICODE = 0x1, 0x2, 0x4

TECLAS = {
    "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
    "intro": 0x0D, "borrar": 0x08, "tab": 0x09, "esc": 0x1B, "espacio": 0x20,
    "izquierda": 0x25, "arriba": 0x26, "derecha": 0x27, "abajo": 0x28,
    "supr": 0x2E, "inicio": 0x24, "fin": 0x23, "repag": 0x21, "avpag": 0x22,
    "f4": 0x73, "f5": 0x74, "punto": 0xBE, "f11": 0x7A, "mas": 0x6B, "menos": 0x6D,
    "volmas": 0xAF, "volmenos": 0xAE, "silencio": 0xAD,
    "play": 0xB3, "siguiente": 0xB0, "anterior": 0xB1,
}
EXTENDIDAS = {0x5B, 0x25, 0x26, 0x27, 0x28, 0x2E, 0x24, 0x23, 0x21, 0x22,
              0xAF, 0xAE, 0xAD, 0xB3, 0xB0, 0xB1}


def codigo_tecla(nombre):
    nombre = nombre.lower()
    if nombre in TECLAS:
        return TECLAS[nombre]
    if len(nombre) == 1 and nombre.isalnum():
        return ord(nombre.upper())
    raise ValueError("Tecla desconocida: " + nombre)


def pulsar_combinacion(teclas):
    """Pulsa varias teclas a la vez (p. ej. ['ctrl','c']) y las suelta."""
    codigos = [codigo_tecla(t) for t in teclas]
    ext = lambda c: TECLA_EXTENDIDA if c in EXTENDIDAS else 0
    abajo = [_tecla(c, 0, ext(c)) for c in codigos]
    arriba = [_tecla(c, 0, ext(c) | TECLA_SUELTA) for c in reversed(codigos)]
    _enviar(*abajo, *arriba)


def escribir_texto(texto):
    entradas = []
    datos = texto.replace("\r\n", "\n").encode("utf-16-le")
    for i in range(0, len(datos), 2):
        unidad = int.from_bytes(datos[i:i + 2], "little")
        if unidad == 10:  # salto de linea -> Intro
            entradas += [_tecla(0x0D), _tecla(0x0D, 0, TECLA_SUELTA)]
        elif unidad == 8:  # "\b" -> borrar (escribir al momento desde el movil)
            entradas += [_tecla(0x08), _tecla(0x08, 0, TECLA_SUELTA)]
        else:
            entradas += [_tecla(0, unidad, TECLA_UNICODE),
                         _tecla(0, unidad, TECLA_UNICODE | TECLA_SUELTA)]
    if entradas:
        _enviar(*entradas)


# ---------------------------------------------------------------------
#  Movil <-> PC: portapapeles, archivos, abrir programas y webs, estado del PC
# ---------------------------------------------------------------------
TROZO_MAX = 400 * 1024            # lo mas que se lee de un archivo en cada peticion
_subidas = {}                      # id -> {"f", "ruta", "final", "n", "t"}
_ofrecidos = {}                    # rutas que el movil puede descargar (las que se le han ensenado)
_extras_cerrojo = threading.Lock()


def _nombre_seguro(nombre):
    nombre = os.path.basename(str(nombre or "").replace("\\", "/"))
    nombre = "".join(c for c in nombre if c not in '<>:"/\\|?*' and ord(c) >= 32).strip(" .")
    return nombre[:150] or "archivo"


def _sin_repetir(carpeta, nombre):
    base, ext = os.path.splitext(nombre)
    ruta, n = os.path.join(carpeta, nombre), 2
    while os.path.exists(ruta):
        ruta = os.path.join(carpeta, "%s (%d)%s" % (base, n, ext))
        n += 1
    return ruta


if EN_WINDOWS:
    _wts = ctypes.WinDLL("wtsapi32")
    _userenv = ctypes.WinDLL("userenv")
    _shell32 = ctypes.WinDLL("shell32")
    _adv32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kx = ctypes.WinDLL("kernel32", use_last_error=True)
    _kx.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
    _kx.GlobalAlloc.restype = ctypes.c_void_p
    _kx.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    _kx.GlobalLock.restype = ctypes.c_void_p
    _kx.GlobalLock.argtypes = (ctypes.c_void_p,)
    _kx.GlobalUnlock.argtypes = (ctypes.c_void_p,)
    _kx.GlobalFree.argtypes = (ctypes.c_void_p,)
    _kx.CloseHandle.argtypes = (wintypes.HANDLE,)
    _wts.WTSQueryUserToken.argtypes = (wintypes.ULONG, ctypes.POINTER(wintypes.HANDLE))
    _shell32.SHGetKnownFolderPath.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p))
    _shell32.DragQueryFileW.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT)
    _shell32.DragQueryFileW.restype = wintypes.UINT
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    user32.OpenClipboard.argtypes = (wintypes.HWND,)
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = (wintypes.UINT,)
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = (wintypes.UINT, ctypes.c_void_p)
    user32.IsClipboardFormatAvailable.argtypes = (wintypes.UINT,)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, ctypes.c_void_p)
    user32.DestroyWindow.argtypes = (wintypes.HWND,)

    class _STARTUPINFO(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class _PROCINFO(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    _adv32.CreateProcessAsUserW.argtypes = (wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p,
                                            ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p,
                                            wintypes.LPCWSTR, ctypes.POINTER(_STARTUPINFO), ctypes.POINTER(_PROCINFO))
    _userenv.CreateEnvironmentBlock.argtypes = (ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.BOOL)
    _userenv.DestroyEnvironmentBlock.argtypes = (ctypes.c_void_p,)

    def _token_usuario():
        """Token de quien usa el PC. El mando va como SYSTEM: asi lo que se abre y se guarda es del usuario.
        None si el mando ya va como el usuario (pruebas) o no hay nadie con la sesion iniciada."""
        tok = wintypes.HANDLE()
        if _wts.WTSQueryUserToken(_kx.WTSGetActiveConsoleSessionId(), ctypes.byref(tok)):
            return tok
        return None

    _CARPETAS = {"descargas": "374DE290-123F-4565-9164-39C4925E467B",
                 "escritorio": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
                 "imagenes": "33E28130-4E1E-4676-835A-98395C3BC3BB",
                 "programas": "A77F5D77-2E2B-44C3-A6A2-ABA601054A51",
                 "programas_todos": "0139D44E-6AFE-49F2-8690-3DAFCAE6FFB8",
                 "perfil": "5E6C858F-0E22-4760-9AFE-EA3317B67173"}
    _CARPETAS = {k: _guid_de(v) for k, v in _CARPETAS.items()}   # ahora: mas abajo _GUID cambia de forma

    def carpeta_usuario(cual):
        tok = _token_usuario()
        try:
            p = ctypes.c_wchar_p()
            g = _CARPETAS[cual]
            if _shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, tok, ctypes.byref(p)) != 0:
                return None
            ruta = p.value
            ole32.CoTaskMemFree(p)
            return ruta
        finally:
            if tok:
                _kx.CloseHandle(tok)

    def abrir_como_usuario(destino):
        """Abre una web, un programa o un archivo como si lo abriera el usuario (no como SYSTEM)."""
        linea = 'explorer.exe "%s"' % destino
        tok = _token_usuario()
        if not tok:                                  # el mando ya va como el usuario
            subprocess.Popen(["explorer.exe", destino], close_fds=True)
            return True
        env = ctypes.c_void_p()
        try:
            _userenv.CreateEnvironmentBlock(ctypes.byref(env), tok, False)
            si = _STARTUPINFO()
            si.cb = ctypes.sizeof(si)
            si.lpDesktop = "winsta0\\default"
            pi = _PROCINFO()
            ok = _adv32.CreateProcessAsUserW(tok, os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe"),
                                             ctypes.create_unicode_buffer(linea), None, None, False,
                                             0x400, env, carpeta_usuario("perfil"), ctypes.byref(si), ctypes.byref(pi))
            if ok:
                _kx.CloseHandle(pi.hThread)
                _kx.CloseHandle(pi.hProcess)
            return bool(ok)
        finally:
            if env:
                _userenv.DestroyEnvironmentBlock(env)
            _kx.CloseHandle(tok)

    # ---- Saber si donde has hecho clic se puede escribir (para abrir solo el teclado del movil) ----
    # Se mira la "rayita que parpadea" (cursor de escribir): primero la de Windows y, si no hay,
    # la que anuncian los programas por accesibilidad (Chrome, Edge, Discord...). Sin PowerShell.
    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                    ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                    ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]

    class _VARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                    ("val", ctypes.c_longlong)] + ([("val2", ctypes.c_longlong)] if ctypes.sizeof(ctypes.c_void_p) == 8 else [])

    _u32c = ctypes.WinDLL("user32")
    _u32c.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO))
    _u32c.GetForegroundWindow.restype = wintypes.HWND
    _u32c.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.c_void_p)
    _u32c.WindowFromPoint.argtypes = (wintypes.POINT,)
    _u32c.WindowFromPoint.restype = wintypes.HWND
    _u32c.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    _u32c.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    _acc = {"dll": None}
    _ACC_ESTADO = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, _VARIANT, ctypes.POINTER(_VARIANT))
    _ACC_SITIO = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_long),
                                    ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_long), _VARIANT)
    _ACC_SOLTAR = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

    def _rayita_windows():
        gi = _GUITHREADINFO(cbSize=ctypes.sizeof(_GUITHREADINFO))
        tid = _u32c.GetWindowThreadProcessId(_u32c.GetForegroundWindow(), None)
        if not tid or not _u32c.GetGUIThreadInfo(tid, ctypes.byref(gi)):
            return None, None
        if not gi.hwndCaret:
            return None, gi
        pt = wintypes.POINT(gi.rcCaret.left, gi.rcCaret.top)
        _u32c.ClientToScreen(gi.hwndCaret, ctypes.byref(pt))
        return (pt.x, pt.y, gi.rcCaret.right - gi.rcCaret.left, gi.rcCaret.bottom - gi.rcCaret.top), gi

    def _rayita_accesible(h):
        """(x, y, ancho, alto) de la rayita que anuncia la ventana por accesibilidad, o None si no hay o esta oculta."""
        p = ctypes.c_void_p()
        try:
            if _acc["dll"] is None:
                d = ctypes.WinDLL("oleacc")
                d.AccessibleObjectFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
                _acc["dll"] = d
            iid = _guid_de("618736E0-3C3D-11CF-810C-00AA00389B71")         # IAccessible
            if _acc["dll"].AccessibleObjectFromWindow(h, 0xFFFFFFF8, ctypes.byref(iid), ctypes.byref(p)) != 0 or not p.value:
                return None                                                  # 0xFFFFFFF8 = OBJID_CARET
            vt = ctypes.cast(ctypes.cast(p, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            yo, est = _VARIANT(vt=3), _VARIANT()                             # VT_I4, CHILDID_SELF
            if _ACC_ESTADO(vt[14])(p, yo, ctypes.byref(est)) == 0 and est.vt == 3 and est.val & 0x8000:
                return None                                                  # STATE_SYSTEM_INVISIBLE
            x, y, w, hh = ctypes.c_long(), ctypes.c_long(), ctypes.c_long(), ctypes.c_long()
            if _ACC_SITIO(vt[22])(p, ctypes.byref(x), ctypes.byref(y), ctypes.byref(w), ctypes.byref(hh), yo) != 0 or hh.value <= 0:
                return None
            return (x.value, y.value, w.value, hh.value)
        except (OSError, ValueError):
            return None
        finally:
            if p.value:
                try:
                    _ACC_SOLTAR(ctypes.cast(ctypes.cast(p, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))[2])(p)
                except OSError:
                    pass

    def se_puede_escribir():
        """Justo despues de un clic: si aparece la rayita de escribir cerca del puntero (hasta 0,3 s)."""
        com = ole32.CoInitializeEx(None, 0)
        try:
            pt = wintypes.POINT()
            _u32c.GetCursorPos(ctypes.byref(pt))
            time.sleep(0.1)
            r, gi = _rayita_windows()
            if r and abs(r[1] + r[3] / 2 - pt.y) < 70:          # programas clasicos (Bloc de notas...)
                return True
            u = _discord_uia("foco", 6)                          # el resto: lo que tiene el foco
            return bool(u and u.get("escribe"))
        except OSError:
            return False
        finally:
            if com in (0, 1):
                ole32.CoUninitialize()

    def lanzar_como_usuario(exe, args, carpeta):
        """Arranca un programa como el usuario (no como SYSTEM), sin ventana."""
        tok = _token_usuario()
        if not tok:
            subprocess.Popen([exe] + args, cwd=carpeta, close_fds=True, creationflags=0x08000000)
            return True
        env = ctypes.c_void_p()
        try:
            _userenv.CreateEnvironmentBlock(ctypes.byref(env), tok, False)
            si = _STARTUPINFO()
            si.cb = ctypes.sizeof(si)
            si.lpDesktop = "winsta0\\default"
            pi = _PROCINFO()
            linea = subprocess.list2cmdline([exe] + args)
            ok = _adv32.CreateProcessAsUserW(tok, exe, ctypes.create_unicode_buffer(linea), None, None, False,
                                             0x400 | 0x08000000, env, carpeta, ctypes.byref(si), ctypes.byref(pi))
            if ok:
                _kx.CloseHandle(pi.hThread)
                _kx.CloseHandle(pi.hProcess)
            return bool(ok)
        finally:
            if env:
                _userenv.DestroyEnvironmentBlock(env)
            _kx.CloseHandle(tok)

    # Procesos: ruta del programa y su linea de ordenes (sin PowerShell ni WMI, rapido)
    _k32p = ctypes.WinDLL("kernel32")
    _k32p.K32EnumProcesses.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _k32p.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32p.OpenProcess.restype = wintypes.HANDLE
    _k32p.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.c_wchar_p, ctypes.POINTER(wintypes.DWORD))
    _k32p.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32p.CloseHandle.argtypes = (wintypes.HANDLE,)
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))

    def procesos():
        """Lista de (pid, ruta del programa, funcion que da su linea de ordenes)."""
        n = 4096
        while True:
            pids = (wintypes.DWORD * n)()
            usado = wintypes.DWORD()
            if not _k32p.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(usado)):
                return []
            if usado.value < ctypes.sizeof(pids):
                break
            n *= 2
        lista = []
        for pid in pids[:usado.value // 4]:
            if not pid or pid == os.getpid():
                continue
            h = _k32p.OpenProcess(0x1000, False, pid)                       # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            try:
                buf = ctypes.create_unicode_buffer(1024)
                largo = wintypes.DWORD(1024)
                if _k32p.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(largo)):
                    lista.append((pid, buf.value))
            finally:
                _k32p.CloseHandle(h)
        return lista

    def linea_de(pid):
        h = _k32p.OpenProcess(0x1000, False, pid)
        if not h:
            return ""
        try:
            buf = ctypes.create_string_buffer(65536)
            if _ntdll.NtQueryInformationProcess(h, 60, buf, len(buf), ctypes.byref(wintypes.ULONG())) != 0:
                return ""                                                    # 60 = ProcessCommandLineInformation
            largo = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort))[0]
            dir_txt = ctypes.cast(ctypes.addressof(buf) + (8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4),
                                  ctypes.POINTER(ctypes.c_void_p))[0]
            return ctypes.wstring_at(dir_txt, largo // 2) if dir_txt else ""
        finally:
            _k32p.CloseHandle(h)

    def matar(pid):
        h = _k32p.OpenProcess(0x0001, False, pid)                            # PROCESS_TERMINATE
        if not h:
            return False
        try:
            return bool(_k32p.TerminateProcess(h, 1))
        finally:
            _k32p.CloseHandle(h)

    def _abrir_portapapeles():
        ventana = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, wintypes.HWND(-3), None, None, None)
        for _ in range(20):
            if user32.OpenClipboard(ventana):
                return ventana
            time.sleep(0.03)
        if ventana:
            user32.DestroyWindow(ventana)
        return None

    def _cerrar_portapapeles(ventana):
        user32.CloseClipboard()
        if ventana:
            user32.DestroyWindow(ventana)

    def leer_portapapeles():
        """Texto copiado en el PC y, si se copiaron archivos en el Explorador, sus rutas."""
        ventana = _abrir_portapapeles()
        if ventana is None:
            return {"ok": False, "error": "portapapeles ocupado"}
        texto, archivos = "", []
        try:
            if user32.IsClipboardFormatAvailable(15):          # CF_HDROP: archivos copiados
                h = user32.GetClipboardData(15)
                if h:
                    for i in range(_shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)):
                        n = _shell32.DragQueryFileW(h, i, None, 0)
                        buf = ctypes.create_unicode_buffer(n + 1)
                        _shell32.DragQueryFileW(h, i, buf, n + 1)
                        archivos.append(buf.value)
            if user32.IsClipboardFormatAvailable(13):          # CF_UNICODETEXT
                h = user32.GetClipboardData(13)
                p = _kx.GlobalLock(h) if h else None
                if p:
                    texto = ctypes.wstring_at(p)
                    _kx.GlobalUnlock(h)
        finally:
            _cerrar_portapapeles(ventana)
        return {"ok": True, "texto": texto[:200000], "archivos": archivos}

    def poner_portapapeles(texto):
        datos = (texto + "\0").encode("utf-16-le")
        ventana = _abrir_portapapeles()
        if ventana is None:
            return False
        try:
            user32.EmptyClipboard()
            h = _kx.GlobalAlloc(0x0002, len(datos))             # GMEM_MOVEABLE
            p = _kx.GlobalLock(h)
            ctypes.memmove(p, datos, len(datos))
            _kx.GlobalUnlock(h)
            if not user32.SetClipboardData(13, h):
                _kx.GlobalFree(h)
                return False
            return True
        finally:
            _cerrar_portapapeles(ventana)

    # ---- Estado del PC ----
    class _MEMSTATUS(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    class _POWER(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]

    _kx.GetTickCount64.restype = ctypes.c_ulonglong
    _cpu_antes = [None]
    _temp = {"valor": None, "cuando": 0.0, "falla": 0}

    def _tiempos_cpu():
        inactivo, kernel, usuario = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        _kx.GetSystemTimes(ctypes.byref(inactivo), ctypes.byref(kernel), ctypes.byref(usuario))
        v = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime
        return v(inactivo), v(kernel) + v(usuario)

    def _leer_temperatura():
        """Temperatura de la placa si Windows la da (no todos los PCs la ofrecen). Se mira como mucho cada 30 s."""
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                "(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop"
                                " | Measure-Object CurrentTemperature -Maximum).Maximum"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, creationflags=0x08000000)
            k = float(r.stdout.strip())
            c = round(k / 10 - 273.15)
            _temp.update(valor=c if 20 < c < 120 else None, falla=0)
        except Exception:
            _temp.update(valor=None, falla=_temp["falla"] + 1)
        _temp["cuando"] = time.time()
        _temp["ocupado"] = False

    def estado_pc():
        inactivo, total = _tiempos_cpu()
        antes = _cpu_antes[0]
        if antes is None or total - antes[1] <= 0:
            time.sleep(0.25)
            antes = (inactivo, total)
            inactivo, total = _tiempos_cpu()
        cpu = 100.0 * (1 - (inactivo - antes[0]) / max(1, total - antes[1]))
        _cpu_antes[0] = (inactivo, total)
        m = _MEMSTATUS()
        m.dwLength = ctypes.sizeof(m)
        _kx.GlobalMemoryStatusEx(ctypes.byref(m))
        p = _POWER()
        _kx.GetSystemPowerStatus(ctypes.byref(p))
        bateria = None if p.BatteryFlag & 128 or p.BatteryLifePercent == 255 else \
            {"nivel": p.BatteryLifePercent, "cargando": p.ACLineStatus == 1}
        # La temperatura se pide aparte (tarda): se devuelve la ultima que se supo
        espera = 30 if _temp["falla"] < 2 else 600
        if time.time() - _temp["cuando"] > espera and not _temp.get("ocupado"):
            _temp["ocupado"] = True
            threading.Thread(target=_leer_temperatura, daemon=True).start()
        try:
            import shutil
            d = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
            disco = {"libre": round(d.free / 2**30), "total": round(d.total / 2**30)}
        except OSError:
            disco = None
        return {"ok": True, "cpu": round(max(0.0, min(100.0, cpu))), "ram": m.dwMemoryLoad,
                "ram_usada": round((m.ullTotalPhys - m.ullAvailPhys) / 2**30, 1), "ram_total": round(m.ullTotalPhys / 2**30, 1),
                "bateria": bateria, "temp": _temp["valor"], "disco": disco,
                "encendido": int(_kx.GetTickCount64() // 1000)}
else:
    _pp = {"texto": "texto de prueba", "archivos": []}

    def carpeta_usuario(cual):
        return os.path.join(os.path.expanduser("~"), {"descargas": "Downloads", "escritorio": "Desktop",
                                                         "imagenes": "Pictures"}.get(cual, ""))

    def abrir_como_usuario(destino):
        print("  [prueba] abrir", destino)
        return True

    _sim_escribir = [False]

    def se_puede_escribir():
        return _sim_escribir[0]

    _sim_ultron = {"on": True}

    def lanzar_como_usuario(exe, args, carpeta):
        print("  [prueba] lanzar", exe, args, carpeta)
        _sim_ultron["on"] = True
        return True

    def procesos():
        b = ultron_base()
        return [(4242, os.path.join(b, "python", "pythonw.exe")), (4243, os.path.join(b, "ollama", "ollama.exe"))] if _sim_ultron["on"] else []

    def linea_de(pid):
        return ""

    def matar(pid):
        print("  [prueba] matar", pid)
        _sim_ultron["on"] = False
        return True

    def leer_portapapeles():
        return dict(ok=True, **_pp)

    def poner_portapapeles(texto):
        _pp["texto"] = texto
        return True

    def estado_pc():
        return {"ok": True, "cpu": 7, "ram": 41, "ram_usada": 6.5, "ram_total": 16.0, "bateria": None,
                "temp": None, "disco": {"libre": 300, "total": 931}, "encendido": 3600}


def carpeta_recibidos():
    descargas = carpeta_usuario("descargas") or os.path.join(CARPETA, "recibidos")
    ruta = os.path.join(descargas, "Mando PC")
    os.makedirs(ruta, exist_ok=True)
    return ruta


def _info_archivo(ruta, donde=""):
    try:
        st = os.stat(ruta)
    except OSError:
        return None
    if not os.path.isfile(ruta):
        return None
    _ofrecidos[os.path.normcase(os.path.abspath(ruta))] = time.time()
    return {"ruta": ruta, "nombre": os.path.basename(ruta), "tam": st.st_size, "fecha": int(st.st_mtime), "donde": donde}


def archivos_del_pc():
    """Lo que se puede mandar al movil: los archivos copiados en el PC y los ultimos de Descargas, Escritorio e Imagenes."""
    copiados = [i for i in (_info_archivo(r, "Copiado") for r in leer_portapapeles().get("archivos", [])) if i]
    vistos, lista = set(), []
    lugares = [("Descargas", carpeta_usuario("descargas")), ("Mando PC", os.path.join(carpeta_usuario("descargas") or "", "Mando PC")),
               ("Escritorio", carpeta_usuario("escritorio")), ("Imágenes", carpeta_usuario("imagenes")),
               ("Capturas", os.path.join(carpeta_usuario("imagenes") or "", "Screenshots"))]
    for donde, carpeta in lugares:
        if not carpeta or not os.path.isdir(carpeta):
            continue
        try:
            with os.scandir(carpeta) as it:
                for e in it:
                    if e.is_file() and not e.name.startswith(("~$", ".")) and not e.name.lower().endswith((".ini", ".lnk", ".url", ".tmp", ".crdownload", ".part", ".parte")):
                        lista.append((e.stat().st_mtime, e.path, donde))
        except OSError:
            pass
    lista.sort(reverse=True)
    recientes = []
    for _, ruta, donde in lista:
        clave_r = os.path.normcase(ruta)
        if clave_r in vistos:
            continue
        vistos.add(clave_r)
        i = _info_archivo(ruta, donde)
        if i:
            recientes.append(i)
        if len(recientes) >= 30:
            break
    return {"ok": True, "copiados": copiados, "recientes": recientes}


def leer_trozo(ruta, pos, n):
    clave_r = os.path.normcase(os.path.abspath(str(ruta)))
    if time.time() - _ofrecidos.get(clave_r, 0) > 3600:
        raise ValueError("Ese archivo no se puede pedir")
    n = max(1, min(int(n), TROZO_MAX))
    with open(clave_r, "rb") as f:
        f.seek(max(0, int(pos)))
        datos = f.read(n)
        tam = os.fstat(f.fileno()).st_size
    return {"ok": True, "datos": base64.b64encode(datos).decode(), "n": len(datos), "tam": tam, "fin": int(pos) + len(datos) >= tam}


def recibir_trozo(orden):
    """El movil manda un archivo a trozos; se guarda en Descargas\\Mando PC del usuario."""
    ident = str(orden.get("id", ""))[:40]
    pos = int(orden.get("pos", 0))
    datos = base64.b64decode(orden.get("datos", "") or "")
    ahora = time.time()
    with _extras_cerrojo:
        for k in [k for k, s in _subidas.items() if ahora - s["t"] > 600]:      # subidas abandonadas
            s = _subidas.pop(k)
            try:
                s["f"].close()
                os.remove(s["ruta"])
            except OSError:
                pass
        s = _subidas.get(ident)
        if pos == 0 and s is None:
            final = _sin_repetir(carpeta_recibidos(), _nombre_seguro(orden.get("nombre")))
            ruta = final + ".parte"
            s = _subidas[ident] = {"f": open(ruta, "wb"), "ruta": ruta, "final": final, "n": 0, "t": ahora}
        if s is None or pos != s["n"]:
            raise ValueError("Se ha perdido un trozo del archivo")
        s["f"].write(datos)
        s["n"] += len(datos)
        s["t"] = ahora
        if s["n"] > 4 * 2**30:
            raise ValueError("Archivo demasiado grande")
        if not orden.get("fin"):
            return {"ok": True, "n": s["n"]}
        _subidas.pop(ident, None)
        s["f"].close()
        final = s["final"] if not os.path.exists(s["final"]) else _sin_repetir(os.path.dirname(s["final"]), os.path.basename(s["final"]))
        os.replace(s["ruta"], final)
    return {"ok": True, "n": s["n"], "guardado": os.path.basename(final)}


_CARPETAS_FEAS = ("administrative tools", "herramientas", "windows tools", "system tools", "powershell", "accessibility",
                  "accesibilidad", "startup", "inicio", "maintenance", "mantenimiento")


def lista_programas():
    """Programas del menu Inicio (para crear botones que los abren)."""
    vistos, lista = set(), []
    feos = ("uninstall", "desinstal", "readme", "léame", "leame", "help", "ayuda", "website", "documentation", "license")
    for cual in ("programas", "programas_todos"):
        raiz = carpeta_usuario(cual)
        if not raiz or not os.path.isdir(raiz):
            continue
        for carpeta, subcarpetas, archivos in os.walk(raiz):
            subcarpetas[:] = [c for c in subcarpetas if not any(x in c.lower() for x in _CARPETAS_FEAS)]
            for a in archivos:
                if not a.lower().endswith((".lnk", ".url")):
                    continue
                nombre = os.path.splitext(a)[0]
                if nombre.startswith("@") or any(f in nombre.lower() for f in feos) or nombre.lower() in vistos:
                    continue
                vistos.add(nombre.lower())
                lista.append({"nombre": nombre, "ruta": os.path.join(carpeta, a)})
    lista.sort(key=lambda x: x["nombre"].lower())
    return {"ok": True, "programas": lista[:400]}


def abrir_destino(destino):
    destino = str(destino or "").strip()
    if not destino or len(destino) > 2000 or '"' in destino or any(ord(c) < 32 for c in destino):
        raise ValueError("Eso no se puede abrir")
    if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(/.*)?$", destino, re.I) and not os.path.exists(destino):
        destino = "https://" + destino                       # "youtube.com" -> web
    if re.match(r"^https?://", destino, re.I):
        pass
    elif re.match(r"^(ms-settings:|spotify:|steam:|discord:|mailto:|shell:)", destino, re.I):
        pass
    elif not os.path.exists(destino):
        raise ValueError("No encuentro eso en el PC")
    return {"ok": abrir_como_usuario(destino)}

# ---------------------------------------------------------------------
#  La app de Android se actualiza sola: el PC baja de GitHub la ultima
#  MandoPC.apk (carpeta app/ del repositorio) y se la da al movil a trozos.
#  app/version.txt = "<versionCode> <sha256 de la apk>"
#  Android solo la instala si va firmada con la misma clave que la que ya tiene.
# ---------------------------------------------------------------------
CARPETA_APP = os.path.join(CARPETA, "app")
_app = {"v": 0, "ruta": None}


def _cargar_app_local():
    try:
        with open(os.path.join(CARPETA_APP, "version.txt"), encoding="utf-8") as f:
            v, suma = f.read().split()[:2]
        ruta = os.path.join(CARPETA_APP, "MandoPC.apk")
        with open(ruta, "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() == suma.lower():
                _app.update(v=int(v), ruta=ruta)
    except (OSError, ValueError):
        pass


def _bajar_web(url):
    import urllib.request
    pet = urllib.request.Request(url, headers={"User-Agent": "MandoPC", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(pet, timeout=60) as r:
        return r.read()


def _buscar_app():
    try:
        with open(os.path.join(CARPETA, "actualizar.txt"), encoding="utf-8") as f:
            base = f.read().strip().rstrip("/")
    except OSError:
        return
    m = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)$", base)
    if not m:
        return
    try:    # la ultima version exacta (GitHub guarda copias viejas unos minutos)
        sha = json.loads(_bajar_web("https://api.github.com/repos/%s/%s/commits/%s" % m.groups()).decode())["sha"]
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            base = "https://raw.githubusercontent.com/%s/%s/%s" % (m.group(1), m.group(2), sha)
    except Exception:
        pass
    try:
        v, suma = _bajar_web(base + "/app/version.txt").decode().split()[:2]
        v = int(v)
    except Exception:
        return                      # todavia no hay app en el repositorio
    if v <= _app["v"]:
        return
    datos = _bajar_web(base + "/app/MandoPC.apk")
    if hashlib.sha256(datos).hexdigest() != suma.lower():
        return
    os.makedirs(CARPETA_APP, exist_ok=True)
    ruta = os.path.join(CARPETA_APP, "MandoPC.apk")
    with open(ruta + ".nuevo", "wb") as f:
        f.write(datos)
    os.replace(ruta + ".nuevo", ruta)
    with open(os.path.join(CARPETA_APP, "version.txt"), "w", encoding="utf-8") as f:
        f.write("%d %s\n" % (v, suma.lower()))
    _app.update(v=v, ruta=ruta)


def vigilar_app():
    _cargar_app_local()
    time.sleep(45)
    while True:
        try:
            _buscar_app()
        except Exception:
            pass
        time.sleep(30 * 60)


def trozo_app(pos, n):
    if not _app["ruta"]:
        raise ValueError("El PC no tiene la app nueva")
    n = max(1, min(int(n), TROZO_MAX))
    with open(_app["ruta"], "rb") as f:
        f.seek(max(0, int(pos)))
        datos = f.read(n)
        tam = os.fstat(f.fileno()).st_size
    return {"ok": True, "datos": base64.b64encode(datos).decode(), "n": len(datos), "tam": tam,
            "fin": int(pos) + len(datos) >= tam}


boton_mantenido = False
ULTIMA_ACTIVIDAD = [0.0]   # cuando llego la ultima orden del movil (para la imagen en directo)


def ejecutar(orden):
    global boton_mantenido
    seguir_escritorio()
    a = orden.get("a")
    if a not in ("ping", "programas", "info", "estado_pc", "ultron_estado"):
        ULTIMA_ACTIVIDAD[0] = time.time()
    if a == "mover":
        dx, dy = int(orden.get("dx", 0)), int(orden.get("dy", 0))
        if dx or dy:
            mover_relativo(dx, dy)
    elif a == "clic":
        _enviar(_raton(IZQ_ABAJO), _raton(IZQ_ARRIBA))
        if orden.get("escribe"):
            return {"ok": True, "mantenido": boton_mantenido, "escribe": se_puede_escribir(), "c": pos_cursor()}
    elif a == "doble":
        _enviar(_raton(IZQ_ABAJO), _raton(IZQ_ARRIBA), _raton(IZQ_ABAJO), _raton(IZQ_ARRIBA))
    elif a == "derecho":
        _enviar(_raton(DER_ABAJO), _raton(DER_ARRIBA))
    elif a == "mantener":
        boton_mantenido = bool(orden.get("on"))
        _enviar(_raton(IZQ_ABAJO if boton_mantenido else IZQ_ARRIBA))
    elif a == "rueda":
        _enviar(_raton(RUEDA, data=int(orden.get("d", 0))))
    elif a == "teclas":
        pulsar_combinacion(orden.get("t", []))
    elif a == "texto":
        escribir_texto(str(orden.get("t", ""))[:5000])
    elif a == "ir":
        ir_a(float(orden.get("x", 0)), float(orden.get("y", 0)))
        clic = orden.get("clic")
        if clic in ("clic", "doble", "derecho"):
            ejecutar({"a": clic})
            if clic == "clic" and orden.get("escribe"):
                if not EN_WINDOWS:
                    _sim_escribir[0] = float(orden.get("x", 1)) < 0.3
                return {"ok": True, "mantenido": boton_mantenido, "escribe": se_puede_escribir(), "c": pos_cursor()}
    elif a == "seleccionar":
        # Arrastrar desde un punto hasta otro (sirve para seleccionar texto)
        x1, y1 = float(orden.get("x1", 0)), float(orden.get("y1", 0))
        x2, y2 = float(orden.get("x2", 0)), float(orden.get("y2", 0))
        ir_a(x1, y1)
        time.sleep(0.05)
        _enviar(_raton(IZQ_ABAJO))
        time.sleep(0.05)
        for i in range(1, 16):
            ir_a(x1 + (x2 - x1) * i / 15, y1 + (y2 - y1) * i / 15)
            time.sleep(0.015)
        _enviar(_raton(IZQ_ARRIBA))
        boton_mantenido = False
    elif a == "programas":
        v = volumen()
        hay_discord = discord_abierto()
        d = estado_discord() if hay_discord else {"silenciado": False, "sordo": False}
        return {"ok": True, "programas": programas_recientes(2), "discord": hay_discord,
                "silenciado": d["silenciado"], "sordo": d["sordo"],
                "volumen": v.get("nivel"), "mudo_pc": v.get("mudo")}
    elif a == "discord_micro":
        return silenciar_discord()
    elif a == "discord_sordo":
        return ensordecer_discord()
    elif a == "volumen":
        return volumen()
    elif a == "volumen_poner":
        return poner_volumen(int(orden.get("nivel", 0)))
    elif a == "volumen_mudo":
        return silenciar_pc()
    elif a == "activar":
        activar_ventana(int(orden.get("id", 0)))
        return {"ok": True, "programas": programas_recientes(2)}
    elif a == "boton":
        # Botones tipo portatil: pulsar y soltar por separado (permite arrastrar)
        abajo = bool(orden.get("abajo"))
        if orden.get("cual") == "derecho":
            _enviar(_raton(DER_ABAJO if abajo else DER_ARRIBA))
        else:
            boton_mantenido = abajo
            _enviar(_raton(IZQ_ABAJO if abajo else IZQ_ARRIBA))
    elif a == "bloquear":
        bloquear_pc()
    elif a in ("apagar", "reiniciar", "suspender"):
        energia(a)
    elif a == "info":
        if EN_WINDOWS:                    # dejar listo el lector de UI Automation para el primer clic
            threading.Thread(target=se_puede_escribir, daemon=True).start()
        return {"ok": True, "ip": IP, "mac": MAC, "puerto": PUERTO, "nombre": socket.gethostname(),
                "bt": BT_DIR, "canal": BT_CANAL, "v": VERSION_PAGINA, "extras": 1, "app": _app["v"],
                "tls": PUERTO_TLS if TLS["ctx"] else 0, "huella": TLS["huella"]}
    elif a == "recibida":
        # El movil ya tiene la clave (la recibio al buscar): dejar de darla a otros
        _marcar_clave_entregada()
    elif a == "pagina":
        # La app del movil se guarda esta pantalla si es mas nueva que la suya
        return {"ok": True, "v": VERSION_PAGINA, "html": PAGINA_TXT}
    elif a == "portapapeles_leer":
        r = leer_portapapeles()
        r.pop("archivos", None)
        return r
    elif a == "portapapeles_poner":
        ok = poner_portapapeles(str(orden.get("t", ""))[:200000])
        if ok and orden.get("pegar"):
            time.sleep(0.05)
            pulsar_combinacion(["ctrl", "v"])
        return {"ok": ok}
    elif a == "archivos_pc":
        return archivos_del_pc()
    elif a == "archivo_leer":
        return leer_trozo(orden.get("ruta"), orden.get("pos", 0), orden.get("n", 256 * 1024))
    elif a == "archivo_subir":
        return recibir_trozo(orden)
    elif a == "programas_pc":
        return lista_programas()
    elif a == "abrir":
        return abrir_destino(orden.get("destino"))
    elif a == "estado_pc":
        return estado_pc()
    elif a == "escribible":
        return {"ok": True, "escribe": se_puede_escribir()}
    elif a == "ultron_estado":
        return {"ok": True, "estado": ultron_estado()}
    elif a == "ultron_apagar":
        return ultron_apagar()
    elif a == "ultron_encender":
        return ultron_encender()
    elif a == "app_info":
        return {"ok": bool(_app["ruta"]), "v": _app["v"],
                "tam": os.path.getsize(_app["ruta"]) if _app["ruta"] else 0}
    elif a == "app_trozo":
        return trozo_app(orden.get("pos", 0), orden.get("n", 256 * 1024))
    elif a != "ping":
        raise ValueError("Orden desconocida")
    return {"ok": True, "mantenido": boton_mantenido, "c": pos_cursor()}


# ---------------------------------------------------------------------
#  Apagar / reiniciar / suspender
# ---------------------------------------------------------------------
def energia(que):
    comandos = {
        "apagar": ["shutdown", "/s", "/t", "5"],
        "reiniciar": ["shutdown", "/r", "/t", "5"],
        # Suspender (si la hibernacion esta activada, Windows puede hibernar)
        "suspender": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
    }
    if EN_WINDOWS:
        subprocess.Popen(comandos[que], creationflags=0x08000000)  # sin ventana
    else:
        print("  [prueba]", comandos[que])


def mac_de(ip):
    """Direccion MAC de la tarjeta de red que usa esta IP (para encender)."""
    if not EN_WINDOWS:
        return "00-00-00-00-00-00"
    orden = ("(Get-NetAdapter -InterfaceIndex (Get-NetIPAddress -IPAddress '%s')"
             ".InterfaceIndex).MacAddress" % ip)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", orden],
                           capture_output=True, text=True, timeout=15,
                           creationflags=0x08000000)
        return r.stdout.strip() or "desconocida"
    except Exception:
        return "desconocida"


# ---------------------------------------------------------------------
#  Servidor web
# ---------------------------------------------------------------------
def leer_clave():
    if os.path.exists(ARCHIVO_CLAVE):
        with open(ARCHIVO_CLAVE, encoding="utf-8") as f:
            clave = f.read().strip()
            if clave:
                return clave
    letras = "abcdefghjkmnpqrstuvwxyz23456789"
    clave = "".join(secrets.choice(letras) for _ in range(6))
    with open(ARCHIVO_CLAVE, "w", encoding="utf-8") as f:
        f.write(clave)
    return clave


def ip_local():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no envia nada, solo elige la red
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


CLAVE = leer_clave()
IP = ip_local()
MAC = mac_de(IP)
_MAC_BUENA = r"^[0-9A-Fa-f]{2}([-:][0-9A-Fa-f]{2}){5}$"


def vigilar_red():
    """Al encender, el mando arranca antes que la red: volver a mirar la IP y la MAC
    hasta tenerlas bien, y despues por si cambian (otro Wi-Fi, otro router...)."""
    global IP, MAC
    while True:
        time.sleep(15)
        try:
            ip = ip_local()
            if ip != IP or not re.match(_MAC_BUENA, MAC or ""):
                IP, MAC = ip, mac_de(ip)
        except Exception:
            pass
        if EN_WINDOWS:
            try:
                soltar_captura()
                if not _ultimas_jpeg or time.time() - _cap["uso"] > 60:
                    _ultimas_jpeg.clear()
            except Exception:
                pass


# ---------------------------------------------------------------------
#  Proteccion de la clave: tras 30 claves mal en un minuto desde el mismo
#  sitio, se le ignora un minuto (asi no se puede probar clave tras clave).
# ---------------------------------------------------------------------
_fallos = {}
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
_fallos_cerrojo = threading.Lock()


def clave_correcta(quien, k):
    ahora = time.time()
    with _fallos_cerrojo:
        f = _fallos.get(quien)
        if f and ahora - f[1] > 60:
            del _fallos[quien]
            f = None
        if f and f[0] >= 30:
            return False
    if secrets.compare_digest(str(k or ""), CLAVE):
        return True
    with _fallos_cerrojo:
        f = _fallos.setdefault(quien, [0, ahora])
        f[0] += 1
        if len(_fallos) > 1000:          # borrar solo los mas viejos (vaciarlo entero dejaria volver a probar)
            for viejo in sorted(_fallos, key=lambda q: _fallos[q][1])[:500]:
                if viejo != quien:
                    del _fallos[viejo]
    return False


# ---------------------------------------------------------------------
#  Ensenar la clave en la pantalla del PC (para un movil nuevo).
#  Solo quien ve la pantalla del ordenador puede leerla.
# ---------------------------------------------------------------------
_ultima_muestra = [0.0]


def mostrar_clave_en_pantalla():
    if time.time() - _ultima_muestra[0] < 15:
        return False
    _ultima_muestra[0] = time.time()

    def ventana():
        texto = ("Un movil quiere conectarse a Mando PC.\n\n"
                 "La clave es:     %s\n\n"
                 "Escribela en el movil. Si no has sido tu, cierra esta ventana.\n"
                 "(Se cierra sola en un minuto.)" % "  ".join(CLAVE.upper()))
        if not EN_WINDOWS:
            print("  [prueba]", texto)
            return
        seguir_escritorio()
        try:
            f = user32.MessageBoxTimeoutW
            f.argtypes = (H, ctypes.c_wchar_p, ctypes.c_wchar_p, wintypes.UINT, wintypes.WORD, wintypes.DWORD)
            # informacion | encima de todo | al frente
            f(None, texto, "Mando PC - clave", 0x40 | 0x1000 | 0x10000 | 0x40000, 0, 60000)
        except Exception:
            user32.MessageBoxW(None, texto, "Mando PC - clave", 0x40 | 0x1000 | 0x10000 | 0x40000)

    threading.Thread(target=ventana, daemon=True).start()
    return True
with open(os.path.join(CARPETA, "pagina.html"), encoding="utf-8") as f:
    PAGINA_TXT = f.read()
    PAGINA = PAGINA_TXT.encode("utf-8")
import re
_v = re.search(r"const VERSION_PAGINA = (\d+)", PAGINA_TXT)
VERSION_PAGINA = int(_v.group(1)) if _v else 0


# ---------------------------------------------------------------------
#  Imagen de la pantalla: JPEG (ligera, para Bluetooth y para usarlo desde fuera)
#  Se usa GDI+ de Windows; si fallara, se manda BMP comprimido como antes.
# ---------------------------------------------------------------------
import tempfile
import threading
import uuid as _uuid

_jpeg_ok = EN_WINDOWS
_jpeg_cerrojo = threading.Lock()
if EN_WINDOWS:
    class _GUID(ctypes.Structure):
        _fields_ = [("b", ctypes.c_ubyte * 16)]

    def _guid(texto):
        g = _GUID()
        ctypes.memmove(ctypes.byref(g), _uuid.UUID(texto).bytes_le, 16)
        return g

    try:
        gdiplus = ctypes.WinDLL("gdiplus")

        class _GdipEntrada(ctypes.Structure):
            _fields_ = [("version", ctypes.c_uint32), ("callback", ctypes.c_void_p),
                        ("sinHilo", wintypes.BOOL), ("sinCodecs", wintypes.BOOL)]

        class _ParamCod(ctypes.Structure):
            _fields_ = [("guid", _GUID), ("num", wintypes.ULONG), ("tipo", wintypes.ULONG),
                        ("valor", ctypes.c_void_p)]

        class _ParamsCod(ctypes.Structure):
            _fields_ = [("cuenta", wintypes.UINT), ("p", _ParamCod * 1)]

        _token = ctypes.c_size_t()
        _ent = _GdipEntrada(version=1)
        if gdiplus.GdiplusStartup(ctypes.byref(_token), ctypes.byref(_ent), None) != 0:
            raise OSError("GDI+")
        gdiplus.GdipCreateBitmapFromScan0.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                     ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        gdiplus.GdipSaveImageToFile.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p)
        gdiplus.GdipDisposeImage.argtypes = (ctypes.c_void_p,)
        _CLSID_JPEG = _guid("557cf401-1a04-11d3-9a73-0000f81ef32e")
        _CALIDAD = _guid("1d5be4b5-fa4a-452d-9cdd-5db35105e7eb")
        _TEMP = os.path.join(tempfile.gettempdir(), "mandopc_%d.jpg" % os.getpid())
        gdiplus.GdipSaveImageToStream.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        _ole32 = ctypes.WinDLL("ole32")
        _ole32.CreateStreamOnHGlobal.argtypes = (ctypes.c_void_p, wintypes.BOOL, ctypes.POINTER(ctypes.c_void_p))
        _ole32.GetHGlobalFromStream.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        _k32 = ctypes.WinDLL("kernel32")
        _k32.GlobalLock.argtypes, _k32.GlobalLock.restype = (ctypes.c_void_p,), ctypes.c_void_p
        _k32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
        _SEEK = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_longlong, wintypes.DWORD,
                                   ctypes.POINTER(ctypes.c_ulonglong))
        _RELEASE = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    except Exception:
        _jpeg_ok = False


_en_memoria = [True]


def _guardar_en_memoria(bmp, params):
    """JPEG directamente a memoria (antes se escribia un archivo temporal en cada imagen)."""
    flujo = ctypes.c_void_p()
    if _ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(flujo)) != 0:
        raise OSError("flujo")
    tabla = ctypes.cast(flujo, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    try:
        if gdiplus.GdipSaveImageToStream(bmp, flujo, ctypes.byref(_CLSID_JPEG), ctypes.byref(params)) != 0:
            raise OSError("jpeg")
        largo = ctypes.c_ulonglong()
        if _SEEK(tabla[5])(flujo, 0, 1, ctypes.byref(largo)) != 0:      # posicion actual = tamano
            raise OSError("seek")
        hg = ctypes.c_void_p()
        if _ole32.GetHGlobalFromStream(flujo, ctypes.byref(hg)) != 0:
            raise OSError("hglobal")
        p = _k32.GlobalLock(hg)
        try:
            return ctypes.string_at(p, largo.value)
        finally:
            _k32.GlobalUnlock(hg)
    finally:
        _RELEASE(tabla[2])(flujo)


def _a_jpeg(w, h, pixeles, calidad):
    """Convierte pixeles BGR (de arriba a abajo, filas multiplo de 4) a JPEG."""
    with _jpeg_cerrojo:
        buf = ctypes.c_char_p(pixeles)          # sin copiar los pixeles
        bmp = ctypes.c_void_p()
        # 0x21808 = 24 bits por pixel (BGR)
        if gdiplus.GdipCreateBitmapFromScan0(w, h, w * 3, 0x21808, buf, ctypes.byref(bmp)) != 0:
            raise OSError("bitmap")
        try:
            q = ctypes.c_ulong(max(20, min(95, int(calidad))))
            params = _ParamsCod(cuenta=1)
            params.p[0].guid = _CALIDAD
            params.p[0].num = 1
            params.p[0].tipo = 4  # numero entero
            params.p[0].valor = ctypes.cast(ctypes.byref(q), ctypes.c_void_p)
            if _en_memoria[0]:
                try:
                    return _guardar_en_memoria(bmp, params)
                except Exception:
                    _en_memoria[0] = False
            if gdiplus.GdipSaveImageToFile(bmp, _TEMP, ctypes.byref(_CLSID_JPEG), ctypes.byref(params)) != 0:
                raise OSError("jpeg")
        finally:
            gdiplus.GdipDisposeImage(bmp)
        with open(_TEMP, "rb") as f:
            return f.read()


_ultimas_jpeg = {}


def imagen_pantalla(ancho, calidad=70):
    """Devuelve (bytes, tipo, comprimido_con_gzip). Si la pantalla no ha cambiado,
    devuelve la misma imagen de antes sin volver a comprimirla."""
    global _jpeg_ok
    w, h, pixeles = capturar(max(200, min(ancho, 2560)))
    if _jpeg_ok:
        try:
            antes = _ultimas_jpeg.get((w, calidad))
            if antes and antes[0] is pixeles:
                return antes[1], "image/jpeg", False
            jpg = _a_jpeg(w, h, pixeles, calidad)
            if len(_ultimas_jpeg) > 4:
                _ultimas_jpeg.clear()
            _ultimas_jpeg[(w, calidad)] = (pixeles, jpg)
            return jpg, "image/jpeg", False
        except Exception:
            _jpeg_ok = False
    cabecera = (b"BM" + struct.pack("<IHHI", 54 + len(pixeles), 0, 0, 54)
                + struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 24, 0, len(pixeles), 0, 0, 0, 0))
    return gzip.compress(cabecera + pixeles, compresslevel=1), "image/bmp", True


# ---------------------------------------------------------------------
#  Bluetooth: el movil se conecta sin Wi-Fi (el movil tiene que estar emparejado con el PC)
#  Mensajes: 4 bytes de largo + contenido.
#    movil -> PC:  {"i": numero, "r": "orden" | "pantalla" | "ws", "d": {...}}
#    PC -> movil:  cabecera JSON + salto de linea + cuerpo
# ---------------------------------------------------------------------
BT_UUID = "6d616e64-6f50-4321-9a00-c0ffee000001"   # identifica a Mando PC
BT_DIR, BT_CANAL = "", 0


def _bt_leer(con, n):
    datos = b""
    while len(datos) < n:
        trozo = con.recv(n - len(datos))
        if not trozo:
            raise ConnectionError("cerrado")
        datos += trozo
    return datos


def _bt_atender(con):
    cerrojo = threading.Lock()
    autorizado = [False]

    def enviar(cab, cuerpo=b""):
        datos = json.dumps(cab).encode() + b"\n" + cuerpo
        with cerrojo:
            con.sendall(struct.pack(">I", len(datos)) + datos)

    ultima = [None]

    def pantalla(i, d):
        try:
            cuerpo, tipo, gz = imagen_pantalla(int(d.get("w", 800)), int(d.get("q", 50)))
            x = ",".join(map(str, pos_cursor()))
            if d.get("nueva") and cuerpo == ultima[0]:     # no ha cambiado: no gastar Bluetooth
                return enviar({"i": i, "e": 304, "t": tipo, "x": x})
            ultima[0] = cuerpo
            enviar({"i": i, "e": 200, "t": tipo, "z": 1 if gz else 0, "x": x}, cuerpo)
        except OSError:
            pass

    try:
        while True:
            largo = struct.unpack(">I", _bt_leer(con, 4))[0]
            if largo > 200000:
                break
            msg = json.loads(_bt_leer(con, largo))
            i, ruta, d = msg.get("i"), msg.get("r"), msg.get("d") or {}
            if ruta == "mostrarClave":
                ok = mostrar_clave_en_pantalla()
                enviar({"i": i, "e": 200, "t": "application/json"}, json.dumps({"ok": ok}).encode())
                continue
            if not autorizado[0]:
                if not clave_correcta("bt:" + str(id(con)), d.get("k")):
                    enviar({"i": i, "e": 403, "t": "application/json"}, b'{"error":"clave"}')
                    continue
                autorizado[0] = True
            if ruta == "pantalla":
                threading.Thread(target=pantalla, args=(i, d), daemon=True).start()
            elif ruta == "ws":       # movimientos del raton: respuesta corta, sin numero
                try:
                    ejecutar(d)
                    if d.get("a") in ("mover", "ir", "ping", "seleccionar"):
                        enviar({"i": None, "t": "application/json"},
                               json.dumps({"c": pos_cursor(), "s": d.get("s")}).encode())
                except Exception:
                    pass
            else:
                try:
                    res, codigo = ejecutar(d), 200
                except Exception as e:
                    res, codigo = {"error": str(e)}, 400
                enviar({"i": i, "e": codigo, "t": "application/json"}, json.dumps(res).encode())
    except (OSError, ValueError, ConnectionError, struct.error):
        pass
    finally:
        try:
            con.close()
        except OSError:
            pass


def _bt_anunciar(direccion, canal):
    """Registra el servicio para que el movil lo encuentre por su UUID (SDP de Windows)."""
    ws2 = ctypes.WinDLL("ws2_32")

    class SOCKADDR_BTH(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("familia", ctypes.c_ushort), ("dir", ctypes.c_ulonglong),
                    ("clase", _GUID), ("puerto", ctypes.c_ulong)]

    class SOCKET_ADDRESS(ctypes.Structure):
        _fields_ = [("sa", ctypes.c_void_p), ("largo", ctypes.c_int)]

    class CSADDR_INFO(ctypes.Structure):
        _fields_ = [("local", SOCKET_ADDRESS), ("remota", SOCKET_ADDRESS),
                    ("tipo", ctypes.c_int), ("protocolo", ctypes.c_int)]

    class WSAQUERYSETW(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("nombre", ctypes.c_wchar_p),
                    ("clase", ctypes.POINTER(_GUID)), ("version", ctypes.c_void_p),
                    ("comentario", ctypes.c_wchar_p), ("espacio", wintypes.DWORD),
                    ("proveedor", ctypes.c_void_p), ("contexto", ctypes.c_wchar_p),
                    ("nprot", wintypes.DWORD), ("prot", ctypes.c_void_p),
                    ("consulta", ctypes.c_wchar_p), ("ndirs", wintypes.DWORD),
                    ("dirs", ctypes.POINTER(CSADDR_INFO)), ("salida", wintypes.DWORD),
                    ("blob", ctypes.c_void_p)]

    clase = _guid(BT_UUID)
    sa = SOCKADDR_BTH(familia=32, dir=int(direccion.replace(":", "") or "0", 16), puerto=canal)
    csa = CSADDR_INFO(local=SOCKET_ADDRESS(ctypes.cast(ctypes.byref(sa), ctypes.c_void_p), ctypes.sizeof(sa)),
                      tipo=1, protocolo=3)
    q = WSAQUERYSETW(dwSize=ctypes.sizeof(WSAQUERYSETW), nombre="Mando PC", clase=ctypes.pointer(clase),
                     comentario="Mando PC", espacio=16, ndirs=1, dirs=ctypes.pointer(csa))
    _bt_anunciar.guardar = (sa, csa, q, clase)   # que no se liberen
    return ws2.WSASetServiceW(ctypes.byref(q), 0, 0) == 0


def arrancar_bluetooth():
    """Abre el Bluetooth en segundo plano. Devuelve un texto para la ventana."""
    global BT_DIR, BT_CANAL
    if not hasattr(socket, "AF_BLUETOOTH"):
        return "no disponible en este sistema"
    try:
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    except OSError:
        return "este PC no tiene Bluetooth o esta apagado"
    for canal in [0xFFFFFFFF if EN_WINDOWS else 0] + list(range(1, 31)):
        try:
            s.bind((getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00"), canal if canal != 0xFFFFFFFF else -1))
            break
        except (OSError, OverflowError, TypeError):
            continue
    else:
        return "no se pudo abrir"
    s.listen(2)
    try:
        BT_DIR, BT_CANAL = s.getsockname()[0].upper(), int(s.getsockname()[1])
    except (OSError, IndexError, ValueError):
        pass
    anunciado = False
    if EN_WINDOWS:
        try:
            anunciado = _bt_anunciar(BT_DIR, BT_CANAL)
        except Exception:
            anunciado = False

    def aceptar():
        while True:
            try:
                con, _ = s.accept()
            except OSError:
                time.sleep(1)
                continue
            threading.Thread(target=_bt_atender, args=(con,), daemon=True).start()

    threading.Thread(target=aceptar, daemon=True).start()
    return "activado (canal %d%s)" % (BT_CANAL, "" if anunciado else ", sin anunciar")



# ---------------------------------------------------------------------
#  Buscar ordenadores: la app pregunta por la red Wi-Fi ("MANDOPC?") y cada PC
#  con Mando PC contesta con su nombre, IP y Bluetooth. La clave solo se da
#  al primer movil (despues hay que escribirla), para que no la coja cualquiera.
# ---------------------------------------------------------------------
PUERTO_BUSCAR = 8766
ARCHIVO_ENTREGADA = os.path.join(CARPETA, "clave_entregada.txt")


def _marcar_clave_entregada():
    if not os.path.exists(ARCHIVO_ENTREGADA):
        try:
            with open(ARCHIVO_ENTREGADA, "w", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
        except OSError:
            pass


def arrancar_busqueda():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", PUERTO_BUSCAR))
    except OSError:
        return "no disponible"

    def atender():
        while True:
            try:
                datos, quien = s.recvfrom(512)
            except OSError:
                time.sleep(1)
                continue
            if not datos.startswith(b"MANDOPC?") or not red_de_confianza(quien[0]):
                continue
            r = {"mandopc": 1, "nombre": socket.gethostname(), "ip": ip_local(), "puerto": PUERTO,
                 "bt": BT_DIR, "canal": BT_CANAL, "mac": MAC}
            if TLS["ctx"]:
                r["tls"], r["huella"] = PUERTO_TLS, TLS["huella"]
            if not os.path.exists(ARCHIVO_ENTREGADA):
                r["clave"] = CLAVE
            try:
                s.sendto(json.dumps(r).encode(), quien)
            except OSError:
                pass

    threading.Thread(target=atender, daemon=True).start()
    return "activada"


def archivo_ultron():
    """Donde deja Ultron su puerto y su llave (carpeta privada del usuario)."""
    if not EN_WINDOWS:
        return os.path.join(os.environ.get("ULTRON_DATOS", ""), "datos", "enlace.json")
    return os.path.join(carpeta_usuario("perfil") or "", "AppData", "Local", "Ultron", "datos", "enlace.json")


def ultron_base():
    """Carpeta donde esta instalado Ultron."""
    return os.path.dirname(os.path.dirname(archivo_ultron()))


def _ultron_procesos():
    """Procesos de Ultron: (pid, "app" | "modelo" | "navegador"). Por ruta completa, nunca solo por nombre."""
    b = os.path.normcase(os.path.abspath(ultron_base())) + os.sep
    app, modelo, nav = b + "python" + os.sep, b + "ollama" + os.sep, []
    lista = []
    for pid, ruta in procesos():
        r = os.path.normcase(ruta)
        if r.startswith(app):
            lista.append((pid, "app"))
        elif r.startswith(modelo):
            lista.append((pid, "modelo"))
        elif os.path.basename(r) in ("chrome.exe", "msedge.exe"):
            nav.append(pid)
    for pid in nav:                     # solo el navegador escondido de Ultron, no el que tu ves
        if "\\ultron\\navegador-oculto" in linea_de(pid).lower():
            lista.append((pid, "navegador"))
    return lista


def _ultron_contesta():
    con = None
    try:
        with open(archivo_ultron(), encoding="utf-8") as f:
            enlace = json.load(f)
        con = http.client.HTTPConnection("127.0.0.1", int(enlace["puerto"]), timeout=2)
        con.request("GET", "/", headers={"Authorization": "Bearer " + enlace["llave"]})
        return con.getresponse().status < 500
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return False
    finally:
        if con:
            con.close()


def ultron_estado():
    """"apagado", "encendido" o "colgado" (en marcha pero no contesta)."""
    try:
        if not any(t == "app" for _, t in _ultron_procesos()):
            return "apagado"
    except OSError:
        return "apagado"
    return "encendido" if _ultron_contesta() else "colgado"


_ultron_cerrojo = threading.Lock()


def ultron_apagar():
    """Cierra Ultron a la fuerza (aunque este colgado) y deja dicho que no se abra solo al encender el PC."""
    with _ultron_cerrojo:
        try:
            d = os.path.join(ultron_base(), "datos")
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, "apagado"), "a").close()
        except OSError:
            pass
        quedan = []
        for vuelta in range(3):
            lista = _ultron_procesos()
            if not lista:
                return {"ok": True, "estado": "apagado"}
            for tipo in ("app", "modelo", "navegador"):      # primero la app, luego el modelo, luego su navegador
                for pid, t in lista:
                    if t == tipo:
                        matar(pid)
            time.sleep(2)
            quedan = _ultron_procesos()
            if not quedan:
                return {"ok": True, "estado": "apagado"}
        return {"ok": False, "estado": "colgado", "error": "Quedan %d procesos de Ultron" % len(quedan)}


def ultron_encender():
    with _ultron_cerrojo:
        b = ultron_base()
        try:
            os.remove(os.path.join(b, "datos", "apagado"))
        except OSError:
            pass
        if any(t == "app" for _, t in _ultron_procesos()):
            return {"ok": True, "estado": "encendido"}
        exe = os.path.join(b, "python", "pythonw.exe")
        if EN_WINDOWS and not os.path.isfile(exe):
            return {"ok": False, "error": "Ultron no está instalado en este ordenador"}
        ok = lanzar_como_usuario(exe, ["-m", "ultron"], os.path.join(b, "app"))
        return {"ok": bool(ok), "estado": "arrancando" if ok else "apagado"}


# ---------------------------------------------------------------------
#  Cifrado (HTTPS/WSS): el PC se crea su propio certificado la primera vez,
#  sin instalar nada (RSA y X.509 hechos aqui mismo con la libreria de Python).
#  El movil solo se fia de la "huella" de este certificado (la aprende al encontrar el PC).
# ---------------------------------------------------------------------
def _primo_probable(n, rondas=40):
    if n < 2:
        return False
    for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d, s = d // 2, s + 1
    for _ in range(rondas):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _primo(bits):
    while True:
        n = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if _primo_probable(n):
            return n


def _der(etiqueta, contenido):
    n = len(contenido)
    if n < 0x80:
        largo = bytes([n])
    else:
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        largo = bytes([0x80 | len(b)]) + b
    return bytes([etiqueta]) + largo + contenido


def _entero(n):
    b = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big")
    return _der(0x02, b)


def _sec(*partes):
    return _der(0x30, b"".join(partes))


def _oid(texto):
    nums = [int(x) for x in texto.split(".")]
    out = bytes([40 * nums[0] + nums[1]])
    for n in nums[2:]:
        trozo = [n & 0x7F]
        n >>= 7
        while n:
            trozo.insert(0, 0x80 | (n & 0x7F))
            n >>= 7
        out += bytes(trozo)
    return _der(0x06, out)


def _pem(tipo, der):
    b = base64.b64encode(der).decode()
    return "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (tipo, "\n".join(b[i:i + 64] for i in range(0, len(b), 64)), tipo)


def crear_certificado(nombre="Mando PC"):
    """Devuelve (cert_pem, llave_pem). RSA 2048, valido 20 anos, firmado por si mismo."""
    e = 65537
    while True:
        p, q = _primo(1024), _primo(1024)
        fi = (p - 1) * (q - 1)
        if p != q and fi % e:
            break
    n = p * q
    d = pow(e, -1, fi)
    llave = _sec(_entero(0), _entero(n), _entero(e), _entero(d), _entero(p), _entero(q),
                 _entero(d % (p - 1)), _entero(d % (q - 1)), _entero(pow(q, -1, p)))
    rsa_alg = _sec(_oid("1.2.840.113549.1.1.1"), _der(0x05, b""))
    firma_alg = _sec(_oid("1.2.840.113549.1.1.11"), _der(0x05, b""))    # sha256WithRSA
    publica = _sec(rsa_alg, _der(0x03, b"\0" + _sec(_entero(n), _entero(e))))
    cn = _sec(_der(0x31, _sec(_oid("2.5.4.3"), _der(0x0C, nombre.encode()))))
    ahora = time.gmtime(time.time() - 86400)
    fin = time.gmtime(time.time() + 20 * 365 * 86400)
    def fecha(t):
        return _der(0x17, time.strftime("%y%m%d%H%M%SZ", t).encode())     # UTCTime (hasta 2049)
    tbs = _sec(_der(0xA0, _entero(2)), _entero(secrets.randbits(63) + 1), firma_alg, cn,
               _sec(fecha(ahora), fecha(fin)), cn, publica)
    resumen = hashlib.sha256(tbs).digest()
    info = _sec(_sec(_oid("2.16.840.1.101.3.4.2.1"), _der(0x05, b"")), _der(0x04, resumen))
    k = (n.bit_length() + 7) // 8
    bloque = b"\x00\x01" + b"\xff" * (k - len(info) - 3) + b"\x00" + info
    firma = pow(int.from_bytes(bloque, "big"), d, n).to_bytes(k, "big")
    cert = _sec(tbs, firma_alg, _der(0x03, b"\0" + firma))
    return _pem("CERTIFICATE", cert), _pem("RSA PRIVATE KEY", llave)


PUERTO_TLS = 8767
ARCHIVO_CERT = os.path.join(CARPETA, "cifrado_cert.pem")
ARCHIVO_LLAVE = os.path.join(CARPETA, "cifrado_llave.pem")
TLS = {"ctx": None, "huella": ""}


def preparar_cifrado():
    """Crea (la primera vez) y carga el certificado. Si algo falla, todo sigue sin cifrar como antes."""
    import ssl
    try:
        if not (os.path.exists(ARCHIVO_CERT) and os.path.exists(ARCHIVO_LLAVE)):
            cert, llave = crear_certificado(socket.gethostname()[:40] or "Mando PC")
            with open(ARCHIVO_LLAVE, "w", encoding="ascii") as f:
                f.write(llave)
            with open(ARCHIVO_CERT, "w", encoding="ascii") as f:
                f.write(cert)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(ARCHIVO_CERT, ARCHIVO_LLAVE)
        with open(ARCHIVO_CERT, encoding="ascii") as f:
            der = ssl.PEM_cert_to_DER_cert(f.read())
        TLS["huella"] = hashlib.sha256(der).hexdigest()
        TLS["ctx"] = ctx
        return "activado"
    except Exception as e:
        TLS["ctx"] = None
        return "no disponible (%s)" % e


def arrancar_cifrado():
    if not TLS["ctx"]:
        return
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", PUERTO_TLS), Manejador)
        # El saludo cifrado se hace en el hilo de cada conexion (Manejador.setup), no aqui
        srv.socket = TLS["ctx"].wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    except OSError as e:
        print("   Cifrado: no se pudo abrir el puerto", PUERTO_TLS, e)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def red_de_confianza(ip):
    try:
        d = ipaddress.ip_address(ip)
        if getattr(d, "ipv4_mapped", None):
            d = d.ipv4_mapped
        return d.is_private or d.is_loopback or d.is_link_local or d in _TAILSCALE
    except ValueError:
        return False


class Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # necesario para WebSocket

    def setup(self):
        self._roto = False
        if hasattr(self.request, "do_handshake"):        # conexion cifrada: saludo aqui, con tiempo limite
            try:
                self.request.settimeout(10)
                self.request.do_handshake()
                self.request.settimeout(None)
            except OSError:                              # (ssl.SSLError tambien es OSError)
                self._roto = True
        super().setup()
        try:   # sin esto Windows junta los mensajes pequenos (el raton) y los retrasa
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

    def handle(self):
        # Solo se atiende a la red de casa, a Tailscale y a este PC: si algun dia el router
        # abriera el puerto a Internet, desde fuera no se podria ni intentar.
        if self._roto or not red_de_confianza(self.client_address[0]):
            self.close_connection = True
            return
        super().handle()

    def _permitir_otros(self):
        # El movil puede tener guardados varios ordenadores y hablar con todos desde la misma pagina.
        # La clave sigue siendo obligatoria en cada orden.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "X-Cursor")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def do_OPTIONS(self):
        self.send_response(204)
        self._permitir_otros()
        self.send_header("Access-Control-Allow-Methods", "POST, GET")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _responder(self, codigo, cuerpo, tipo="application/json"):
        self.send_response(codigo)
        self._permitir_otros()
        self.send_header("Content-Type", tipo + "; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        ruta = urlparse(self.path).path
        if ruta == "/ws":
            return self._websocket()
        if ruta == "/video":
            return self._video()
        if ruta.startswith("/ultron/"):
            return self._ultron(ruta)
        if ruta in ("/", "/index.html"):
            self._responder(200, PAGINA, "text/html")
        else:
            self._responder(404, b"{}")

    def do_POST(self):
        ruta = urlparse(self.path).path
        if ruta.startswith("/ultron/api/"):
            return self._ultron(ruta)
        if ruta not in ("/orden", "/pantalla", "/mostrar-clave"):
            return self._responder(404, b"{}")
        try:
            largo = min(int(self.headers.get("Content-Length", 0)), 600000)
            orden = json.loads(self.rfile.read(largo) or b"{}")
            if not isinstance(orden, dict):
                raise ValueError
        except (ValueError, json.JSONDecodeError):
            return self._responder(400, b'{"error":"datos"}')
        if ruta == "/mostrar-clave":
            return self._responder(200, json.dumps({"ok": mostrar_clave_en_pantalla()}).encode())
        if not clave_correcta(self.client_address[0], orden.get("k")):
            return self._responder(403, b'{"error":"clave"}')
        if ruta == "/pantalla":
            try:
                w, q = int(orden.get("w", 960)), int(orden.get("q", 70))
            except (TypeError, ValueError):
                w, q = 960, 70
            return self._enviar_pantalla(w, q)
        try:
            res = ejecutar(orden)
        except Exception as e:
            return self._responder(400, json.dumps({"error": str(e)}).encode())
        self._responder(200, json.dumps(res).encode())

    # ---- Ultron: es otro programa que solo acepta conexiones de este PC. Aqui se comprueba
    # la clave del movil y se le pasa la peticion, marcada como venida del movil. ----
    def _ultron(self, ruta):
        ruta = ruta[len("/ultron"):]
        if ruta != "/" and not clave_correcta(self.client_address[0], self.headers.get("X-Clave")):
            self.close_connection = True
            return self._responder(403, b'{"error":"clave"}')
        try:
            largo = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            largo = -1
        if not 0 <= largo <= 300000:
            self.close_connection = True
            return self._responder(413, b'{"error":"datos"}')
        cuerpo = self.rfile.read(largo) if largo else None
        con = None
        try:
            with open(archivo_ultron(), encoding="utf-8") as f:
                enlace = json.load(f)
            con = http.client.HTTPConnection("127.0.0.1", int(enlace["puerto"]), timeout=60)
            con.request(self.command, ruta, cuerpo, {"Authorization": "Bearer " + enlace["llave"], "X-Ultron-Origen": "movil"})
            r = con.getresponse()
            tipo = r.getheader("Content-Type", "application/json").split(";")[0]
            if tipo != "text/event-stream":
                datos = r.read()
                if r.status == 403 and b'"llave"' in datos:
                    raise OSError("Ultron esta arrancando")     # aun no ha escrito su llave nueva
                return self._responder(r.status, datos, tipo)
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            if con:
                con.close()
            return self._responder(503, "{\"error\":\"Ultron no est\u00e1 en marcha en el ordenador\"}".encode("utf-8"))
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                trozo = r.read1(65536)
                if not trozo:
                    break
                self.wfile.write(trozo)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            pass
        finally:
            con.close()

    # ---- WebSocket: conexion continua para que el raton vaya fluido ----
    def _ws_enviar(self, obj):
        datos = json.dumps(obj).encode()
        n = len(datos)
        cab = bytes([0x81, n]) if n < 126 else bytes([0x81, 126]) + struct.pack(">H", n)
        self.wfile.write(cab + datos)
        self.wfile.flush()

    # ---- Imagen en directo: el PC manda la pantalla seguida por un WebSocket ----
    # Mientras el movil ensena una imagen, el PC ya esta preparando la siguiente
    # (hasta 2 en camino) y solo manda imagen nueva si la pantalla ha cambiado.
    def _ws_abrir(self):
        llave = self.headers.get("Sec-WebSocket-Key")
        if not llave or "websocket" not in self.headers.get("Upgrade", "").lower():
            self._responder(400, b"{}")
            return False
        acepto = base64.b64encode(hashlib.sha1(
            (llave + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", acepto)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        return True

    def _ws_leer(self):
        leer = self.rfile.read
        cab = leer(2)
        if len(cab) < 2:
            return None
        op, n = cab[0] & 0x0F, cab[1] & 0x7F
        if n == 126:
            n = struct.unpack(">H", leer(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", leer(8))[0]
        if n > 100000:
            return None
        mascara = leer(4) if cab[1] & 0x80 else b"\0\0\0\0"
        return op, bytes(b ^ mascara[i % 4] for i, b in enumerate(leer(n)))

    def _ws_mandar(self, datos, op):
        n = len(datos)
        if n < 126:
            cab = bytes([0x80 | op, n])
        elif n < 65536:
            cab = bytes([0x80 | op, 126]) + struct.pack(">H", n)
        else:
            cab = bytes([0x80 | op, 127]) + struct.pack(">Q", n)
        self.wfile.write(cab + datos)
        self.wfile.flush()

    def _video(self):
        if not self._ws_abrir():
            return
        est = {"w": 960, "q": 60, "ok": False, "vivo": True, "camino": 0}
        cond = threading.Condition()

        def leer():
            try:
                while True:
                    m = self._ws_leer()
                    if m is None or m[0] == 8:
                        break
                    if m[0] != 1:
                        continue
                    try:
                        o = json.loads(m[1])
                    except ValueError:
                        continue
                    with cond:
                        if not est["ok"]:
                            if not clave_correcta(self.client_address[0], o.get("k")):
                                break
                            est["ok"] = True
                        if "w" in o:
                            est["w"] = max(200, min(int(o["w"]), 2560))
                        if "q" in o:
                            est["q"] = max(20, min(int(o["q"]), 95))
                        if o.get("a") == "listo":
                            est["camino"] = max(0, est["camino"] - 1)
                        cond.notify_all()
            except (OSError, ValueError, struct.error):
                pass
            with cond:
                est["vivo"] = False
                cond.notify_all()

        threading.Thread(target=leer, daemon=True).start()
        ultima, ultimo_cursor, enviada, aviso = None, None, 0.0, 0.0
        try:
            while True:
                with cond:
                    while est["vivo"] and (not est["ok"] or est["camino"] >= 2):
                        cond.wait(1)
                    if not est["vivo"]:
                        break
                    w, q = est["w"], est["q"]
                cuerpo, tipo, gz = imagen_pantalla(w, q)
                cursor = pos_cursor()
                if cuerpo is ultima or (cuerpo == ultima and time.time() - enviada < 30):
                    ahora = time.time()
                    if cursor != ultimo_cursor or ahora - aviso > 5:
                        # solo se ha movido el puntero (o un aviso pequeno de "sigo aqui")
                        self._ws_mandar(json.dumps({"c": cursor}).encode(), 1)
                        ultimo_cursor, aviso = cursor, ahora
                    # Mientras usas el mando se mira muy a menudo (mas fluido); si no tocas
                    # nada, cada vez mas despacio para no gastar el ordenador
                    reposo = ahora - max(ULTIMA_ACTIVIDAD[0], enviada)
                    time.sleep(0.03 if reposo < 3 else 0.08 if reposo < 20 else 0.2 if reposo < 120 else 0.4)
                    continue
                cab = json.dumps({"t": tipo, "z": 1 if gz else 0, "c": cursor}).encode()
                with cond:
                    est["camino"] += 1
                self._ws_mandar(struct.pack(">H", len(cab)) + cab + cuerpo, 2)
                ultima, ultimo_cursor, enviada = cuerpo, cursor, time.time()
        except (OSError, ValueError):
            pass

    def _websocket(self):
        llave = self.headers.get("Sec-WebSocket-Key")
        if not llave or "websocket" not in self.headers.get("Upgrade", "").lower():
            return self._responder(400, b"{}")
        acepto = base64.b64encode(hashlib.sha1(
            (llave + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", acepto)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        autorizado = False
        leer = self.rfile.read
        while True:
            cab = leer(2)
            if len(cab) < 2:
                break
            op, n = cab[0] & 0x0F, cab[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", leer(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", leer(8))[0]
            if n > 100000:
                break
            mascara = leer(4) if cab[1] & 0x80 else b"\0\0\0\0"
            datos = bytes(b ^ mascara[i % 4] for i, b in enumerate(leer(n)))
            if op == 8:  # cerrar
                break
            if op == 9:  # ping -> pong
                self.wfile.write(bytes([0x8A, len(datos)]) + datos)
                continue
            if op != 1:
                continue
            try:
                orden = json.loads(datos)
            except ValueError:
                continue
            if not isinstance(orden, dict):
                continue
            if not autorizado:
                if not clave_correcta(self.client_address[0], orden.get("k")):
                    self._ws_enviar({"error": "clave"})
                    break
                autorizado = True
            try:
                ejecutar(orden)
                if orden.get("a") in ("mover", "ir", "ping", "seleccionar"):
                    # Devolver la posicion real del puntero para dibujarlo en el movil
                    self._ws_enviar({"c": pos_cursor(), "s": orden.get("s")})
            except Exception:
                pass

    def _enviar_pantalla(self, ancho, calidad=70):
        """Envia la pantalla (JPEG; o BMP comprimido si no se puede)."""
        cuerpo, tipo, gz = imagen_pantalla(ancho, calidad)
        self.send_response(200)
        self._permitir_otros()
        self.send_header("Content-Type", tipo)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("X-Cursor", ",".join(map(str, pos_cursor())))
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *args):
        pass  # sin mensajes por cada movimiento


def main():
    sys.setswitchinterval(0.001)      # el hilo del raton entra antes aunque la imagen se este preparando
    if os.name == "nt":
        try:                          # prioridad "por encima de lo normal": el raton no se frena si el PC va cargado
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.SetPriorityClass.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x8000)
        except Exception:
            pass
    ip = IP
    print()
    print("  ============================================")
    print("   MANDO MOVIL funcionando")
    print("  ============================================")
    print()
    print("   En la app Mando PC del movil pulsa 'Anadir ordenador' y escribe:")
    print()
    print(f"      Direccion IP:  {ip}")
    print(f"      Clave:         {CLAVE}")
    print()
    print("   (Sin la app: abre el navegador del movil y escribe")
    print(f"    http://{ip}:{PUERTO}/#{CLAVE} )")
    print()
    print("   (Movil y ordenador en la misma red Wi-Fi.)")
    print("   Para apagar el mando, cierra esta ventana.")
    print()
    print(f"   Para encender el PC desde el movil (Wake-on-LAN):")
    print(f"      MAC: {MAC}     IP: {ip}")
    print()
    print("   Bluetooth:", arrancar_bluetooth())
    print("   Busqueda desde el movil:", arrancar_busqueda())
    print()
    threading.Thread(target=vigilar_red, daemon=True).start()
    threading.Thread(target=vigilar_app, daemon=True).start()
    print("   Cifrado:", preparar_cifrado())
    arrancar_cifrado()
    servidor = ThreadingHTTPServer(("0.0.0.0", PUERTO), Manejador)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
