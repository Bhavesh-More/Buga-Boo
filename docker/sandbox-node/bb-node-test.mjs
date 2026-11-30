#!/usr/bin/env node
// Run the project's vitest or jest and write a pytest-json-report compatible document, so the
// pipeline (reproduce, localize, contract, revert check) treats every language the same way.
// Test IDs are "<repo-relative file>::<full test name>". Offline: node_modules must exist.
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { relative } from "node:path";

const WORK = process.env.BB_WORKDIR ?? "/workspace";
const OUT = `${WORK}/.bugaboo/pytest-report.json`;
const RAW = process.env.BB_RAW ?? "/tmp/bb-raw.json";
const TIMEOUT_MS = 60000;
const ANSI = /\u001b\[[0-9;]*m/g;

const files = [...new Set(process.argv.slice(2).map((i) => i.split("::")[0]).filter(Boolean))];
let pkg = {};
try {
  pkg = JSON.parse(readFileSync(`${WORK}/package.json`, "utf8"));
} catch {
  console.error("bb-node-test: package.json is missing or not JSON");
  process.exit(2);
}
const deps = { ...pkg.dependencies, ...pkg.devDependencies };
const bin = (n) => `${WORK}/node_modules/.bin/${n}`;

let cmd;
let args;
if (deps.vitest && existsSync(bin("vitest"))) {
  cmd = bin("vitest");
  args = ["run", "--reporter=json", `--outputFile=${RAW}`, `--testTimeout=${TIMEOUT_MS}`, ...files];
} else if (deps.jest && existsSync(bin("jest"))) {
  cmd = bin("jest");
  args = ["--json", `--outputFile=${RAW}`, "--ci", `--testTimeout=${TIMEOUT_MS}`, ...files];
} else {
  console.error("bb-node-test: no vitest or jest in node_modules (install dependencies first)");
  process.exit(2);
}

const run = spawnSync(cmd, args, { cwd: WORK, stdio: ["ignore", "inherit", "inherit"] });

let raw;
try {
  raw = JSON.parse(readFileSync(RAW, "utf8"));
} catch {
  console.error("bb-node-test: the runner wrote no JSON report");
  process.exit(run.status ?? 1);
}

function crashOf(messages) {
  const text = (messages ?? []).join("\n").replace(ANSI, "");
  const frames = [];
  for (const m of text.matchAll(new RegExp(`(${WORK}/[^\\s():]+):(\\d+):\\d+`, "g"))) {
    if (m[1].includes("/node_modules/")) continue;
    frames.push({ path: m[1], lineno: Number(m[2]) });
  }
  let message = text.split("\n").find((l) => l.trim()) ?? "";
  message = message.slice(0, 500);
  if (/exceeded timeout|timed out|timeout of/i.test(text)) {
    message = `Timeout (>${TIMEOUT_MS / 1000}.0s) from pytest-timeout: ${message}`;
  }
  const first = frames[0] ?? {};
  return { path: first.path, lineno: first.lineno, message, traceback: frames };
}

const tests = [];
const collectors = [];
for (const file of raw.testResults ?? []) {
  const rel = relative(WORK, file.name ?? file.file ?? "");
  const asserts = file.assertionResults ?? [];
  if (file.status === "failed" && asserts.length === 0) {
    collectors.push({ nodeid: rel, outcome: "failed" });
    continue;
  }
  for (const a of asserts) {
    const outcome = a.status === "passed" ? "passed" : a.status === "failed" ? "failed" : "skipped";
    const name = a.fullName ?? [...(a.ancestorTitles ?? []), a.title].join(" ");
    const test = { nodeid: `${rel}::${name}`, outcome };
    if (outcome === "failed") {
      const crash = crashOf(a.failureMessages ?? [file.message]);
      test.call = { crash: { path: crash.path, lineno: crash.lineno, message: crash.message }, traceback: crash.traceback };
    }
    tests.push(test);
  }
}

mkdirSync(`${WORK}/.bugaboo`, { recursive: true });
writeFileSync(OUT, JSON.stringify({ exitcode: run.status ?? 1, tests, collectors }));
process.exit(run.status ?? 1);
