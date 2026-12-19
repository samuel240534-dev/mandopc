// MandoPC.exe: arranca el mando con el Python que va dentro de la carpeta (no hace falta instalar nada)
#include <windows.h>
#include <stdio.h>
int main(void) {
    wchar_t dir[MAX_PATH], cmd[MAX_PATH * 3];
    GetModuleFileNameW(NULL, dir, MAX_PATH);
    wchar_t *p = wcsrchr(dir, L'\\'); if (p) *p = 0;
    SetCurrentDirectoryW(dir);
    SetConsoleTitleW(L"Mando PC");
    swprintf(cmd, MAX_PATH * 3, L"\"%ls\\python\\python.exe\" -u \"%ls\\mando.py\"", dir, dir);
    STARTUPINFOW si = { sizeof(si) }; PROCESS_INFORMATION pi;
    if (!CreateProcessW(NULL, cmd, NULL, NULL, TRUE, 0, NULL, dir, &si, &pi)) {
        printf("No se pudo arrancar el mando. Comprueba que la carpeta 'python' esta junto a MandoPC.exe.\n");
        system("pause"); return 1;
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 0; GetExitCodeProcess(pi.hProcess, &code);
    if (code) { printf("\nEl mando se ha cerrado con un error (mira arriba).\n"); system("pause"); }
    return (int)code;
}
