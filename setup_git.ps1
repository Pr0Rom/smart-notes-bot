# =============================================================
# setup_git.ps1
# Run this script ONCE after installing Git to:
#   1. Configure your Git identity
#   2. Initialize the repo
#   3. Verify .gitignore hides secrets
#   4. Stage only safe files
#   5. Create the initial commit
#
# Usage (in PowerShell, from the project folder):
#   .\setup_git.ps1
# =============================================================

Write-Host ""
Write-Host "=============================" -ForegroundColor Cyan
Write-Host " Smart Notes Bot — Git Setup" -ForegroundColor Cyan
Write-Host "=============================" -ForegroundColor Cyan
Write-Host ""

# --- Step 1: Configure Git identity (edit these two lines) ---
$name  = Read-Host "Enter your GitHub name  (e.g. John Doe)"
$email = Read-Host "Enter your GitHub email (e.g. john@example.com)"

git config --global user.name  "$name"
git config --global user.email "$email"
Write-Host ""
Write-Host "[OK] Git identity configured." -ForegroundColor Green

# --- Step 2: Initialize the repository ---
git init
Write-Host "[OK] Repository initialized." -ForegroundColor Green

# --- Step 3: Verify .gitignore is working ---
Write-Host ""
Write-Host "Checking which files Git would track..." -ForegroundColor Yellow
$tracked = git status --short

# Safety check: abort if .env or notes.json would be committed
if ($tracked -match "\.env" -or $tracked -match "notes\.json") {
    Write-Host ""
    Write-Host "[ERROR] .gitignore is NOT protecting your secrets!" -ForegroundColor Red
    Write-Host "  .env or notes.json appears in git status."        -ForegroundColor Red
    Write-Host "  Aborting. Fix .gitignore before continuing."       -ForegroundColor Red
    exit 1
} else {
    Write-Host "[OK] .env and notes.json are correctly ignored." -ForegroundColor Green
}

# --- Step 4: Stage safe files only ---
git add bot.py
git add requirements.txt
git add .gitignore
git add README.md

# Confirm what is staged
Write-Host ""
Write-Host "Files staged for commit:" -ForegroundColor Yellow
git diff --cached --name-only

# --- Step 5: Initial commit ---
git commit -m "Initial commit: Smart Notes Bot v5.0"

Write-Host ""
Write-Host "=============================" -ForegroundColor Green
Write-Host " Initial commit created!" -ForegroundColor Green
Write-Host "=============================" -ForegroundColor Green
Write-Host ""
Write-Host "Next steps to push to GitHub:" -ForegroundColor Cyan
Write-Host "  1. Create a NEW repository on github.com (no README, no .gitignore)"
Write-Host "  2. Copy the repo URL (e.g. https://github.com/yourname/smart-notes-bot.git)"
Write-Host "  3. Run:"
Write-Host "       git remote add origin <YOUR_REPO_URL>"
Write-Host "       git branch -M main"
Write-Host "       git push -u origin main"
Write-Host ""
