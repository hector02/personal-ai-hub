#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 -c 'import sys; assert sys.version_info >= (3,10), "Requires Python 3.10+"'
python3 -m venv .venv
.venv/bin/python -m pip install pypdf python-docx openpyxl
.venv/bin/python -m unittest discover -v
echo "Start the Hub with .venv/bin/python hub.py"
