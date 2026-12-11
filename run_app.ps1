Set-Location C:\Users\shive\blr-food-rater
$host.UI.RawUI.WindowTitle = "BLR Food Rater - Streamlit app (keep open)"
Write-Host "Starting the app at http://localhost:8501  (close this window to stop it)" -ForegroundColor Cyan
.\.venv\Scripts\python -m streamlit run app.py --server.port 8501 --server.headless true --browser.gatherUsageStats false
