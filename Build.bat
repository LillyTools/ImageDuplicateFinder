@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

echo ========================================
echo  Image Duplicate Finder - Package Setup
echo ========================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python을 찾을 수 없습니다.
    echo Python 3.8 이상을 설치하고 PATH에 추가한 뒤 다시 실행하세요.
    pause
    exit /b 1
)

python --version
if errorlevel 1 (
    echo [ERROR] Python 실행에 실패했습니다.
    pause
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)"
if errorlevel 1 (
    echo [ERROR] Python 3.8 이상이 필요합니다.
    pause
    exit /b 1
)

if not exist "requirements.txt" (
    echo [ERROR] requirements.txt 파일을 찾을 수 없습니다.
    pause
    exit /b 1
)

echo.
echo [1/3] pip 업데이트...
python -m pip install --upgrade pip
if errorlevel 1 (
    echo [ERROR] pip 업데이트에 실패했습니다.
    pause
    exit /b 1
)

echo.
echo [2/3] 필요한 패키지 설치...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] 패키지 설치에 실패했습니다.
    pause
    exit /b 1
)

echo.
echo [3/3] 설치된 패키지 의존성 검사...
python -m pip check
if errorlevel 1 (
    echo [ERROR] 패키지 의존성 검사에 실패했습니다.
    pause
    exit /b 1
)

echo.
echo ========================================
echo  [SUCCESS] 패키지 설치가 완료되었습니다.
echo  이제 run.bat 또는 python run.py로 실행하세요.
echo ========================================
pause
exit /b 0
