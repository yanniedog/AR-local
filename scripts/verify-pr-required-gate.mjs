#!/usr/bin/env node
// Genuine closeout verifier; legacy synthetic fixture method retired.
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const r=spawnSync(process.execPath,[fileURLToPath(new URL('./verify-closeout-genuine.mjs',import.meta.url)),...process.argv.slice(2)],{stdio:'inherit'});process.exitCode=r.status??2;
