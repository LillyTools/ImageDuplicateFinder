@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

echo ========================================
echo  Image Duplicate Finder - Build Check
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

echo.
echo [1/2] Python 구문 검사...
python tests\check_syntax.py
if errorlevel 1 (
    echo.
    echo [FAIL] 구문 검사에 실패했습니다.
    pause
    exit /b 1
)

echo.
echo [2/2] 테스트 실행...
for %%F in (tests\test_*.py) do (
    echo.
    echo --- %%F ---
    python "%%F"
    if errorlevel 1 (
        echo.
        echo [FAIL] 테스트 실패: %%F
        pause
        exit /b 1
    )
)

echo.
echo ========================================
echo  [SUCCESS] Build check completed.
echo  실행 파일을 패키징하지 않고 구문 및 테스트만 검사했습니다.
echo ========================================
pause
exit /b 0
