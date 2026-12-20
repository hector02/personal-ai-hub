# Version 0.3 — see V03.md for PDF import, embedding setup and upgrade instructions.

# Personal AI Hub — prototype 0.1

A Windows PC simulates an always-on home AI appliance. It runs a local web UI,
SQLite personal memory and text documents, and local Ollama model inference.
No cloud API key or Python package dependencies.
## Technical Architecture

           Personal AI Hub V0.2
                    │
          Browser Interface
             index.html
                    │
              Python Backend
                 hub.py
                    │
          ┌─────────┴─────────┐
          │                   │
    Personal Memory     Inference Layer
       SQLite             engines.py
                              │
                    ┌─────────┴─────────┐
                    │                   │
                 Ollama             llama.cpp
                    │                   │
                    └─────────┬─────────┘
                              │
                       Windows Laptop

## Windows setup
1. Install Python 3.10+ from https://www.python.org/downloads/windows/ (enable PATH).
2. Install Ollama for Windows from https://ollama.com/download/windows.
3. In PowerShell, set the environment variable Ollama documents for disabling cloud
   features, then completely quit and restart Ollama (relaunch from Start after
   signing out/in if needed):
   
   `[Environment]::SetEnvironmentVariable("OLLAMA_NO_CLOUD", "1", "User")`
   
   Alternatively edit %USERPROFILE%\.ollama\server.json to include
   `"disable_ollama_cloud": true` while retaining any existing settings, then restart.
   Ollama docs: https://docs.ollama.com/faq
4. Open PowerShell and download a small model (internet needed once):
   
   `ollama pull qwen2.5:3b`
   
   For a low-memory PC, try `ollama pull qwen2.5:1.5b`. For 16 GB+ RAM,
   try a 7B model later; performance depends on hardware and available memory.
5. Extract the ZIP and double-click Start-Hub.bat. Browser opens at
   http://127.0.0.1:8765. Keep the console open. Stop with Ctrl+C.
   If port is occupied, run `py -3 hub.py --port 8766`.
6. If Ollama is not installed yet, you can still save memory, import text files
   and search records.

## Demo
Save a synthetic memory titled "Demo car insurance" containing
"Demo vehicle insurance expires on 1 January 2027. Policy number DEMO-123."
Ask "When does my demo car insurance expire?" Select a local model first.
See excerpts returned by keyword retrieval. Disconnect the internet after
downloading the model and repeat the demo. The model may misinterpret dates;
always verify against its excerpts. Chat records persist across restarts.
The interface stores chat text, but source excerpts are shown for the current
response only and are not separately saved.

## Scope / privacy
The server is bound to 127.0.0.1 and uses a per-process request token; it is
not intended for network exposure and has no multi-user access control.
The backend only sends model requests to 127.0.0.1:11434 and excludes
explicit cloud models. Disable cloud features in Ollama and verify offline.
This app stores extracted text and chat in data/hub.sqlite3; it is NOT encrypted.
No automatic access to emails/photos/files, no document upload to the cloud,
no background capture, no autonomous actions. Import only synthetic or
non-sensitive records until OS disk encryption, access controls and data
handling are reviewed. Deleting records is ordinary SQLite deletion rather
than guaranteed secure erase; also clear chat if a record appears there.
Back up the data folder after stopping the server. PDF/OCR, semantic search,
mobile access, authentication, multi-user isolation and encryption are future
features. Current document retrieval is lexical keyword overlap.
