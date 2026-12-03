@echo off
setlocal
set ROOT=%~dp0
echo === Registering Windows Task Scheduler Jobs (API-First, No Login/Browser Required) ===
schtasks /Create /TN "EMI_Daily_Price_Refresh" /TR "\"%ROOT%RUN_DAILY_REFRESH.bat\"" /SC DAILY /ST 07:00 /F
schtasks /Create /TN "EMI_Watchlist_Evening" /TR "\"%ROOT%RUN_WATCHLIST_REFRESH.bat\"" /SC DAILY /ST 19:00 /F
schtasks /Create /TN "EMI_Weekly_Discovery" /TR "\"%ROOT%RUN_WEEKLY_DISCOVERY.bat\"" /SC WEEKLY /D SUN /ST 08:00 /F
schtasks /Create /TN "EMI_Monthly_Category_Sync" /TR "\"%ROOT%RUN_MONTHLY_CATEGORY_SYNC.bat\"" /SC MONTHLY /D 1 /ST 06:00 /F
schtasks /Create /TN "EMI_Missed_Run_Recovery" /TR "\"%ROOT%RUN_RECOVER_MISSED.bat\"" /SC ONLOGON /F
echo Done. Use REMOVE_SCHEDULE.bat to unregister.
endlocal
