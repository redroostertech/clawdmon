'use strict';
/**
 * clawdmon Node.js capture SDK.
 *
 * Two lines to instrument an app:
 *
 *   const clawdmon = require('./clawdmon');
 *   clawdmon.init({ dsn: 'http://localhost:5305', release: 'myapp@1.2.3' });
 *
 * Registers handlers for uncaughtException and unhandledRejection, parses
 * V8 stack traces into structured frames (file, line, column, function,
 * in_app), and ships normalized events to the clawdmon ingest endpoint.
 *
 * Zero dependencies (uses the built-in http/https). Capture failures are
 * swallowed so telemetry never crashes the host app.
 */
const http = require('http');
const https = require('https');
const os = require('os');
const path = require('path');
const { URL } = require('url');

let client = null;
const breadcrumbs = [];
const MAX_BREADCRUMBS = 50;

function init(options = {}) {
  if (!options.dsn) throw new Error('clawdmon.init requires a dsn');
  client = {
    endpoint: options.dsn.replace(/\/+$/, '') + '/events?source=native',
    release: options.release || null,
    environment: options.environment || 'production',
    commit: options.commit || process.env.CLAWDMON_COMMIT || null,
    repo: options.repo || null,
    timeout: options.timeout || 5000,
    cwd: options.appRoot ? path.resolve(options.appRoot) : process.cwd(),
  };
  if (options.installHandlers !== false) installHandlers();
  return client;
}

function addBreadcrumb(message, category = '', level = 'info', data = {}) {
  breadcrumbs.push({
    timestamp: new Date().toISOString(),
    message: String(message),
    category,
    level,
    data,
  });
  if (breadcrumbs.length > MAX_BREADCRUMBS) breadcrumbs.shift();
}

function captureException(err) {
  if (!client || !err) return;
  try {
    send(buildEvent(err));
  } catch (_) {
    /* never throw out of capture */
  }
}

function installHandlers() {
  process.on('uncaughtException', (err) => {
    captureException(err);
  });
  process.on('unhandledRejection', (reason) => {
    captureException(reason instanceof Error ? reason : new Error(String(reason)));
  });
}

function isInApp(file) {
  if (!file) return false;
  if (file.includes('node_modules') || file.startsWith('node:') ||
      file.startsWith('internal/')) {
    return false;
  }
  return path.resolve(file).startsWith(client.cwd);
}

// Parse a V8 stack string into frames (outermost last -> we reverse to match
// the schema's outermost-first convention).
function parseStack(stack) {
  const frames = [];
  const lines = (stack || '').split('\n').slice(1); // drop the message line
  const re = /at\s+(?:(.+?)\s+\()?(?:(.+?):(\d+):(\d+))\)?$/;
  for (const raw of lines) {
    const m = raw.trim().match(re);
    if (!m) continue;
    const file = m[2];
    frames.push({
      function: m[1] || '<anonymous>',
      filename: file,
      abs_path: file,
      lineno: parseInt(m[3], 10),
      colno: parseInt(m[4], 10),
      in_app: isInApp(file),
    });
  }
  return frames.reverse();
}

function buildEvent(err) {
  return {
    exception_type: (err && err.name) || 'Error',
    message: (err && err.message) || String(err),
    frames: parseStack(err && err.stack),
    release: client.release,
    commit: client.commit,
    repo: client.repo,
    language: 'javascript',
    runtime: 'node ' + process.version,
    environment: client.environment,
    server_name: os.hostname(),
    timestamp: new Date().toISOString(),
    breadcrumbs: breadcrumbs.slice(),
    sdk_name: 'clawdmon-node',
    sdk_version: '1.0.0',
    source: 'native',
  };
}

function send(event) {
  const body = Buffer.from(JSON.stringify(event));
  const url = new URL(client.endpoint);
  const lib = url.protocol === 'https:' ? https : http;
  const req = lib.request(
    {
      hostname: url.hostname,
      port: url.port,
      path: url.pathname + url.search,
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Content-Length': body.length,
      },
      timeout: client.timeout,
    },
    (res) => res.resume() // drain
  );
  req.on('error', () => {}); // swallow transport errors
  req.on('timeout', () => req.destroy());
  req.write(body);
  req.end();
}

module.exports = { init, captureException, addBreadcrumb, parseStack, buildEvent };
