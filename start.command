#!/bin/bash
# ============================================================
# vault — desktop launcher (macOS / Linux)
# Double-click this file to start the web UI.
# Auto-installs everything the first time.
# ============================================================

cd "$(dirname "$0")"

# Colors
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
RED='\033[0;31m'
NC='\033[0m'

echo ""
echo " ========================================"
echo "  vault is starting..."
echo " ========================================"
echo ""

# ---- 1. Check Python ----
if ! command -v python3 &>/dev/null; then
    echo -e "${RED}[X]${NC} Python 3 is not installed or not on your PATH."
    echo "    macOS: brew install python"
    echo "    Linux: apt install python3 python3-venv python3-pip"
    echo "    Or download from https://python.org/downloads/"
    read -p "Press Enter to exit..."
    exit 1
fi
echo -e "${GREEN}[V]${NC} Python 3 found"

# ---- 2. Create venv if missing ----
if [ ! -f ".venv/bin/python" ]; then
    echo -e "${YELLOW}[..]${NC} Creating virtual environment..."
    python3 -m venv .venv
    if [ $? -ne 0 ]; then
        echo -e "${RED}[X]${NC} Failed to create venv"
        read -p "Press Enter to exit..."
        exit 1
    fi
    echo -e "${GREEN}[V]${NC} Venv created"
fi
echo -e "${GREEN}[V]${NC} Venv ready"

# ---- 3. Install deps if missing ----
if [ ! -f ".venv/bin/streamlit" ]; then
    echo -e "${YELLOW}[..]${NC} Installing dependencies (this may take a minute the first time)..."
    source .venv/bin/activate
    python -m pip install --upgrade pip --quiet
    pip install streamlit python-dotenv --quiet
    if [ $? -ne 0 ]; then
        echo -e "${RED}[X]${NC} Failed to install dependencies"
        echo "    Check your internet connection and try again."
        read -p "Press Enter to exit..."
        exit 1
    fi
    pip install -e . --quiet
    if [ $? -ne 0 ]; then
        echo -e "${RED}[X]${NC} Failed to install vault package"
        read -p "Press Enter to exit..."
        exit 1
    fi
    echo -e "${GREEN}[V]${NC} Dependencies installed"
fi
echo -e "${GREEN}[V]${NC} Streamlit ready"
echo ""

# ---- 4. Open browser ----
echo -e "${YELLOW}[..]${NC} Opening browser to http://localhost:8501"
sleep 1
open http://localhost:8501 2>/dev/null || xdg-open http://localhost:8501 2>/dev/null

# ---- 5. Launch streamlit ----
echo -e "${YELLOW}[..]${NC} Starting vault"
echo ""
echo "    Press Ctrl+C in this window to stop."
echo ""
.venv/bin/streamlit run vault_ui.py --server.headless true --browser.gatherUsageStats false
