# ComputeTorrent Provider Node - Installation Guide

## 📦 Package Contents

- `desktop/` - Provider application source code
- `README.txt` - Quick start guide
- `Install-ComputeTorrent.ps1` - Installation script (for exe version)
- `Uninstall-ComputeTorrent.ps1` - Uninstallation script
- This installation guide

## 🔧 Prerequisites

### Required:
1. **Windows 10/11** (64-bit)
2. **Docker Desktop** - MUST be installed and running
   - Download from: https://www.docker.com/products/docker-desktop
   - Must be started before running provider
3. **Python 3.10 or higher**
   - Download from: https://www.python.org/downloads/
   - Check "Add Python to PATH" during installation

### Optional:
- Node.js 22+ (for building from source)
- Inno Setup (for creating Windows installer)

## 🚀 Installation Methods

### Method 1: Run from Source (Recommended)

This is the easiest method and doesn't require building an executable.

**Steps:**

1. **Extract this package** to a permanent location (e.g., `C:\ComputeTorrent\`)

2. **Install Docker Desktop** if not already installed
   - Download and install from docker.com
   - Start Docker Desktop
   - Wait until Docker is fully running (whale icon in system tray should be stable)

3. **Verify Python installation**
   - Open PowerShell or Command Prompt
   - Run: `python --version` or `py --version`
   - Should show Python 3.10 or higher

4. **Navigate to desktop folder**
   ```powershell
   cd "path\to\INSTALLER-PACKAGE\desktop"
   ```

5. **Run the application**
   - Double-click `Run-Provider.bat`
   - OR run in PowerShell: `.\Run-Provider.bat`

The batch file will:
- Check Python installation
- Install required dependencies automatically
- Launch the Provider UI

### Method 2: Install Pre-built Executable

If `ComputeTorrent_Seeder.exe` is included in this package:

1. **Right-click** on `Install-ComputeTorrent.ps1`
2. Select **"Run with PowerShell"**
3. The installer will:
   - Copy executable to `%LOCALAPPDATA%\Programs\ComputeTorrent\`
   - Create Start Menu shortcut
4. Launch **"ComputeTorrent Seeder"** from Start Menu

### Method 3: Build Executable Yourself

If you want to build your own exe:

1. Install Python 3.10+ and Node.js 22+
2. Navigate to the build directory:
   ```powershell
   cd "path\to\project\08-provider-node\05-desktop-app-shell"
   ```
3. Run the build script:
   ```powershell
   .\build_installer.ps1
   ```
4. The exe will be created in the `dist\` folder

## 🎮 Using the Provider Application

### First Launch:

1. **Hardware Detection** - Application will detect your CPU, GPU, RAM, and Docker status
2. **Enter Coordinator Details**:
   - WebSocket URL (e.g., `ws://127.0.0.1:8000/ws/provider` for local)
   - Enrollment code (get from coordinator)
3. **Start Contributing** - Click to begin accepting tasks

### Configuration:

- Set resource limits (CPU %, RAM, GPU usage)
- Pause/Resume contribution
- View earnings and statistics
- See contribution history

## 🐛 Troubleshooting

### Error: "Petals layer exited: ValidationError: local time must be within 3 seconds"

**Cause:** Your system time is incorrect.

**Fix:**
1. Right-click on time in taskbar
2. Select "Adjust date/time"
3. Turn OFF "Set time automatically"
4. Click "Change" and set to current date/time
5. Turn ON "Set time automatically"
6. Click "Sync now"
7. Restart Docker Desktop
8. Restart Provider application

**Quick Fix Script:** Run `QUICK-FIX-TIME-ERROR.ps1` as Administrator

### Error: "Docker is not running"

**Fix:**
1. Open Docker Desktop application
2. Wait until it's fully started
3. Restart Provider application

### Error: "Python is not installed"

**Fix:**
1. Download Python from python.org
2. Install with "Add to PATH" checked
3. Restart your terminal/PowerShell
4. Try again

### Error: "Module not found" or Import errors

**Fix:**
```powershell
cd desktop
pip install -r requirements.txt
```

### Application won't start

**Fix:**
1. Check Docker Desktop is running
2. Check Python is installed: `python --version`
3. Check logs in `%LOCALAPPDATA%\ComputeTorrent\`
4. Try running from PowerShell to see error messages:
   ```powershell
   cd desktop
   python main.py
   ```

## 📁 File Locations

### Application Files:
- **Source version**: Where you extracted the package
- **Installed version**: `%LOCALAPPDATA%\Programs\ComputeTorrent\`

### Model Cache:
- `%LOCALAPPDATA%\ComputeTorrent\models\`
- Models are downloaded on-demand and cached here

### Logs & Data:
- `%LOCALAPPDATA%\ComputeTorrent\`

## 🗑️ Uninstallation

### For Source Version:
Simply delete the extracted folder. Optionally delete:
- `%LOCALAPPDATA%\ComputeTorrent\` (model cache and data)

### For Installed Executable:
1. Right-click `Uninstall-ComputeTorrent.ps1`
2. Select "Run with PowerShell"
3. Optionally delete model cache: `%LOCALAPPDATA%\ComputeTorrent\`

## 🔄 Updating

### Source Version:
1. Download latest package
2. Extract to same location (overwrite)
3. Run `Run-Provider.bat` again

### Installed Version:
1. Run `Uninstall-ComputeTorrent.ps1`
2. Install new version using `Install-ComputeTorrent.ps1`

## ⚙️ Advanced Configuration

### Change Provider Port:
Edit the coordinator URL to use different port. Default is 31330.

### Resource Limits:
Configure in the UI:
- CPU usage percentage
- RAM limit
- GPU memory limit (if CUDA available)

### Network Configuration:
For LAN access, use coordinator's private IP instead of 127.0.0.1.

## 📝 System Requirements

- **OS**: Windows 10/11 (64-bit)
- **CPU**: Modern multi-core processor
- **RAM**: 8 GB minimum, 16 GB recommended
- **Storage**: 20 GB free space (for Docker and models)
- **GPU**: Optional (NVIDIA with CUDA for faster inference)
- **Network**: Stable internet connection

## 🆘 Support

### Check Documentation:
- `README.txt` - Quick start
- `FIX-TIME-SYNC-ISSUE.md` - Time sync error detailed fix
- `desktop\README.md` - Desktop app details

### Logs Location:
- Application logs: Check PowerShell/terminal output
- Docker logs: `docker logs <container-name>`
- Provider logs: `%LOCALAPPDATA%\ComputeTorrent\`

### Common Issues:
1. **Time sync errors** - Fix system time
2. **Docker not detected** - Start Docker Desktop
3. **Connection refused** - Check coordinator URL and network
4. **Out of memory** - Reduce resource limits or close other apps

## 📊 What Gets Downloaded

On first run, the provider will download:
1. Model weights (on-demand, via WebTorrent)
2. Docker images for inference runtime
3. Python dependencies (automatically installed)

This may take several GB of disk space depending on which models are assigned.

## 🔒 Security Notes

- Provider runs in sandboxed Docker containers
- Models are verified with SHA-256 checksums
- No direct internet access from inference containers
- All communication via WebSocket to coordinator
- Credentials stored locally on your machine only

## 🎯 Next Steps

1. ✅ Install prerequisites (Docker, Python)
2. ✅ Extract package to permanent location
3. ✅ Run `desktop\Run-Provider.bat`
4. ✅ Configure coordinator connection
5. ✅ Start contributing!

---

**Version**: 2026.11.08-ui4  
**Network Revision**: 2  
**Protocol**: Petals + WebTorrent + libp2p
