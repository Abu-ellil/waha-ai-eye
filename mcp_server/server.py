"""WAHA AI EYE MCP server. Run with: python -m mcp_server.server
Tools are intentionally limited to camera status/snapshot and event retrieval.
"""
import base64, json, os, urllib.request, urllib.parse
from mcp.server.fastmcp import FastMCP
API=os.getenv('WAHA_CORE_URL','http://127.0.0.1:8765').rstrip('/')
mcp=FastMCP('waha-ai-eye')
def request(path, method='GET', data=None):
    body=json.dumps(data).encode() if data is not None else None
    req=urllib.request.Request(API+path,data=body,method=method,headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=15) as response: return json.loads(response.read().decode())
@mcp.tool()
def camera_status() -> str:
    """Return the current EZVIZ camera stream status."""
    return json.dumps(request('/api/camera/status'),ensure_ascii=False)
@mcp.tool()
def camera_snapshot() -> str:
    """Capture a JPEG snapshot from the currently running camera. Returns metadata and base64 image data."""
    result=request('/api/camera/snapshot')
    return json.dumps(result,ensure_ascii=False)
@mcp.tool()
def events_search(limit: int=20, event_type: str='') -> str:
    """Search recent recorded camera events. Limit is clamped by WAHA Core."""
    path=f'/api/events?limit={max(1,min(limit,100))}'
    if event_type: path+='&event_type='+urllib.parse.quote(event_type)
    return json.dumps(request(path),ensure_ascii=False)
@mcp.tool()
def events_add(event_type: str, description: str, confidence: float=0.0) -> str:
    """Add an observation to the local event log. Only record observations supported by actual analysis."""
    return json.dumps(request('/api/events','POST',{'event_type':event_type,'description':description,'confidence':confidence,'source':'hermes'}),ensure_ascii=False)
if __name__=='__main__': mcp.run(transport=os.getenv('WAHA_MCP_TRANSPORT','stdio'))
