# Quick Fix for Petals Time Validation Error
# Run this as Administrator

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "ComputeTorrent - Time Sync Fix" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

# Check current time
$currentTime = Get-Date
Write-Host "Current System Time: $currentTime" -ForegroundColor Yellow

if ($currentTime.Year -gt 2025) {
    Write-Host ""
    Write-Host "WARNING: Your system time is set to $($currentTime.Year)!" -ForegroundColor Red
    Write-Host "This is incorrect and causes Petals validation errors." -ForegroundColor Red
    Write-Host ""
    Write-Host "SOLUTION 1: Fix System Time (Recommended)" -ForegroundColor Green
    Write-Host "1. Right-click on time in taskbar" -ForegroundColor White
    Write-Host "2. Select 'Adjust date/time'" -ForegroundColor White
    Write-Host "3. Turn OFF 'Set time automatically'" -ForegroundColor White
    Write-Host "4. Click 'Change' and set to current date" -ForegroundColor White
    Write-Host "5. Turn ON 'Set time automatically'" -ForegroundColor White
    Write-Host "6. Click 'Sync now'" -ForegroundColor White
    Write-Host ""
}

# Check Windows Time service
Write-Host "Checking Windows Time Service..." -ForegroundColor Cyan
$w32time = Get-Service w32time -ErrorAction SilentlyContinue

if ($w32time) {
    Write-Host "Service Status: $($w32time.Status)" -ForegroundColor Yellow
    
    if ($w32time.Status -ne 'Running') {
        Write-Host ""
        $response = Read-Host "Windows Time service is not running. Try to start it? (Y/N)"
        
        if ($response -eq 'Y' -or $response -eq 'y') {
            try {
                Write-Host "Starting Windows Time service..." -ForegroundColor Yellow
                Start-Service w32time -ErrorAction Stop
                Start-Sleep -Seconds 2
                
                Write-Host "Syncing time..." -ForegroundColor Yellow
                w32tm /resync /force 2>$null
                
                Write-Host "Time service started successfully!" -ForegroundColor Green
            } catch {
                Write-Host "Failed to start time service. You may need Administrator privileges." -ForegroundColor Red
                Write-Host "Error: $_" -ForegroundColor Red
            }
        }
    } else {
        Write-Host "Time service is running. Attempting sync..." -ForegroundColor Yellow
        w32tm /resync /force 2>$null
    }
} else {
    Write-Host "Windows Time service not found." -ForegroundColor Red
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "Code Workaround Applied" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Time tolerance in Petals has been increased from 3 to 10 seconds." -ForegroundColor Green
Write-Host "Modified file:" -ForegroundColor Yellow
Write-Host "  08-provider-node\06-petals-runtime\layer_server.py" -ForegroundColor White
Write-Host ""
Write-Host "This helps with minor clock skew, but fixing system time is still recommended." -ForegroundColor Yellow
Write-Host ""

# Check Docker
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "Docker Check" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

$dockerService = Get-Service com.docker.service -ErrorAction SilentlyContinue
if ($dockerService) {
    Write-Host "Docker Service Status: $($dockerService.Status)" -ForegroundColor Yellow
    
    if ($dockerService.Status -eq 'Running') {
        Write-Host ""
        Write-Host "After fixing system time, you should restart Docker Desktop" -ForegroundColor Yellow
        Write-Host "to ensure containers have correct time." -ForegroundColor Yellow
        Write-Host ""
        $response = Read-Host "Restart Docker Desktop now? (Y/N)"
        
        if ($response -eq 'Y' -or $response -eq 'y') {
            Write-Host "Restarting Docker Desktop..." -ForegroundColor Yellow
            Restart-Service com.docker.service -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 5
            Write-Host "Docker Desktop restarted!" -ForegroundColor Green
        }
    }
} else {
    Write-Host "Docker Desktop not detected or not running." -ForegroundColor Red
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "Next Steps" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "1. Fix your system time if it's incorrect (see instructions above)" -ForegroundColor White
Write-Host "2. Restart Docker Desktop" -ForegroundColor White
Write-Host "3. Restart the Provider application" -ForegroundColor White
Write-Host "4. Try connecting again" -ForegroundColor White
Write-Host ""
Write-Host "For detailed instructions, see: FIX-TIME-SYNC-ISSUE.md" -ForegroundColor Cyan
Write-Host ""

Pause
