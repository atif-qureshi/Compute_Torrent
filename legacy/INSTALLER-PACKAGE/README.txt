ComputeTorrent Provider Node - Installer Package
================================================

OPTION 1: Run from Source (Recommended if PyInstaller build failed)
-------------------------------------------------------------------
1. Install Python 3.10+ from python.org
2. Install Docker Desktop and ensure it is running
3. Navigate to the 'desktop' folder
4. Double-click 'Run-Provider.bat' 
   OR
   Right-click 'Run-Provider.bat' and select "Run as Administrator"

The batch file will:
- Check Python installation
- Install required dependencies automatically
- Launch the Provider application

OPTION 2: Use Pre-built Executable (If available)
--------------------------------------------------
If ComputeTorrent_Seeder.exe exists in this package:
1. Right-click Install-ComputeTorrent.ps1 and choose "Run with PowerShell"
2. Launch ComputeTorrent Seeder from the Start Menu

Prerequisites:
--------------
- Docker Desktop (REQUIRED) - must be running
- Python 3.10+ (for source version)
- Windows 10/11

Model Files:
------------
Model weights are fetched on demand from the configured WebTorrent network.
They are cached under: %LOCALAPPDATA%\ComputeTorrent\models

Uninstallation:
---------------
- For executable install: Run Uninstall-ComputeTorrent.ps1
- For source version: Simply delete the application folder
- Model cache will be retained unless manually deleted

Support:
--------
For issues, check the logs in the application directory or the 
%LOCALAPPDATA%\ComputeTorrent folder.
