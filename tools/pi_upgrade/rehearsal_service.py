#!/usr/bin/env python3
"""Published-core-only service activation is not qualified.

Use authenticated sandbox evidence validation through the retained-source
controller. No host-network candidate import is allowed by this endpoint.
"""
import sys

def main():
    print('BLOCKED: published-core-only native service scope is unqualified',file=sys.stderr)
    return 2

if __name__=='__main__':raise SystemExit(main())
