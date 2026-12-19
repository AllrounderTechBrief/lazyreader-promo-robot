@echo off
cd /d "%~dp0"
set /p REPO=Paste your repo address (https://github.com/YOURNAME/lazyreader-promo-robot.git): 
git init -b main
git add -A
git commit -m "Promo robot"
git remote add origin %REPO%
git pull origin main --allow-unrelated-histories --no-edit
git push -u origin main
pause
