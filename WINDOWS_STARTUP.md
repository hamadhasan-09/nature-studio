# Windows startup

Open **Settings & Audit** and enable **Start Nature Studio automatically with Windows**. Studio creates one current-user Run entry under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. No administrator rights are required.

The portable entry points to `NatureStudio.exe --home "<data-home>" --minimized`. Keep the executable in its registered location. Use **Repair Startup Registration** after moving or updating the build.

Closing the window hides it in the tray when the tray is available. Use the tray menu to reopen the window, pause, resume, stop the worker or exit. When no tray is available, Studio keeps a taskbar window available.

To verify startup, save other work, sign out of Windows and sign back in. Check that Studio starts minimized and resumes unfinished work. Windows may require your own sign-in. Use **Exit Studio** to stop the worker cleanly. Disable the startup checkbox before uninstalling.
