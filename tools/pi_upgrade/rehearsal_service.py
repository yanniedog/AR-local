#!/usr/bin/env python3
"""Native operational rehearsal endpoint, not the AR production dashboard.

A real ordinary Linux service imports the deployed exact producer checkout and
reconciles the actual published core; no synthetic data or simulated process.
"""
from __future__ import annotations
import argparse,hashlib,json,os,subprocess,sys
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from public_core import qualify

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for p in ('production-root','manifest','core','manifest-sha256','core-sha256'):parser.add_argument('--'+p,required=True)
    parser.add_argument('--port',type=int,required=True);args=parser.parse_args()
    if os.geteuid()==0 or not 1024<=args.port<=65535:raise ValueError('ordinary service and unprivileged loopback port required')
    root=Path(args.production_root).resolve()
    for name,digest in ((args.manifest,args.manifest_sha256),(args.core,args.core_sha256)):
        p=Path(name)
        if p.resolve()!=p or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=digest:raise ValueError('evidence changed')
    commit=subprocess.check_output(['/usr/bin/git','--no-optional-locks','-C',str(root),'rev-parse','HEAD'],text=True,timeout=5).strip()
    result={'commit':commit,'financial':qualify(root,args.manifest,args.core),'scope':'genuine published core only; not production dashboard or raw source audit'}
    raw=json.dumps(result,sort_keys=True).encode()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path!='/health':self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    with ThreadingHTTPServer(('127.0.0.1',args.port),Handler) as server:server.serve_forever()
if __name__=='__main__':main()
