@echo off
setlocal
echo === Removing Windows Task Scheduler Jobs ===
schtasks /Delete /TN "EMI_Daily_Price_Refresh" /F 2>nul
schtasks /Delete /TN "EMI_Watchlist_Evening" /F 2>nul
schtasks /Delete /TN "EMI_Weekly_Discovery" /F 2>nul
schtasks /Delete /TN "EMI_Monthly_Category_Sync" /F 2>nul
schtasks /Delete /TN "EMI_Missed_Run_Recovery" /F 2>nul
echo Scheduled tasks removed.
endlocal
