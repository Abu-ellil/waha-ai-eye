"""PyInstaller entry point for the packaged WAHA Core service."""
import os
import uvicorn
from backend.app import app

if __name__ == '__main__':
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('WAHA_PORT', '8765')), log_level='info')
