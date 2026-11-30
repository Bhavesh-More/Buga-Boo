#!/usr/bin/env node
// Run a JavaScript or TypeScript repository's tests (vitest, jest or node:test) and write a
// pytest-json-report compatible document, so the pipeline (reproduce, localize, contract,
// revert check) treats every language the same way.
//
// Test IDs are "<repo-relative file>::<full test name>". Monorepos work: every package that has
// a `test` script and a supported runner is run from its own directory. Offline: node_modules
// must exist (bb-node-install runs first, in its own container).
import {
  readFileSync,
  writeFileSync,
  mkdirSync,
  existsSync,
  readdirSync,
} from "node:fs";
import { spawnSync } from "node:child_process";
import { relative, join, resolve } from "node:path";

const WORK = resolve(process.env.BB_WORKDIR ?? "/workspace");
const TMP = process.env.BB_TMP ?? "/tmp";
const OUT = `${WORK}/.bugaboo/pytest-report.json`;
const TIMEOUT_MS = 60000;
const ANSI = /\u001b\[[0-9;]*m/g;
const SKIP_DIRS = new Set(["node_modules", "dist", "build", "coverage", ".next", ".turbo"]);
const TEST_FILE = /\.(test|spec)\.[cm]?[tj]sx?$/;
const WORKSPACE_SCRIPT = /\b(turbo|lerna|nx)\b|pnpm\s+(-r|--recursive|run\s+-r)|npm\s+run\s+\S+\s+--workspaces/;

const wanted = process.argv.slice(2).map((i) => i.split("::")[0]).filter(Boolean);
const wantedSet = new Set(wanted);

function readJson(path) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return null;
  }
}

function walk(dir, visit) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (!SKIP_DIRS.has(entry.name) && !entry.name.startsWith(".")) walk(join(dir, entry.name), visit);
    } else {
      visit(join(dir, entry.name));
    }
  }
}

function binFor(dir, name) {
  for (const base of [dir, WORK]) {
    const path = join(base, "node_modules", ".bin", name);
    if (existsSync(path)) return path;
  }
  return null;
}

// "node --test game/*.test.ts lib/*.test.ts" -> the glob arguments after --test.
function nodeTestPatterns(script) {
  const tokens = script.split(/\s+/);
  const at = tokens.indexOf("--test");
  if (at < 0) return [];
  const out = [];
  for (const t of tokens.slice(at + 1)) {
    if (/^(&&|\|\||;|\|)$/.test(t)) break;
    if (!t.startsWith("-")) out.push(t.replace(/^\.\//, ""));
  }
  return out;
}

function globToRegex(glob) {
  let re = "";
  for (let i = 0; i < glob.length; i++) {
    const c = glob[i];
    if (c === "*" && glob[i + 1] === "*") {
      re += ".*";
      i += glob[i + 2] === "/" ? 2 : 1;
    } else if (c === "*") re += "[^/]*";
    else if (c === "?") re += "[^/]";
    else re += c.replace(/[.+^${}()|[\]\\]/g, "\\$&");
  }
  return new RegExp(`^${re}$`);
}

function runnerFor(dir, pkg, rootPkg) {
  const deps = { ...rootPkg?.dependencies, ...rootPkg?.devDependencies, ...pkg.dependencies, ...pkg.devDependencies };
  const script = String(pkg.scripts?.test ?? "");
  if (deps.vitest && binFor(dir, "vitest")) return "vitest";
  if (deps.jest && binFor(dir, "jest")) return "jest";
  if (/\bnode\s+(--[\w-]+(=\S+)?\s+)*--test\b/.test(script) || /\bnode\s+--test\b/.test(script)) return "nodetest";
  return null;
}

function discoverPackages() {
  const rootPkg = readJson(join(WORK, "package.json"));
  if (!rootPkg) {
    console.error("bb-node-test: package.json is missing or not JSON");
    process.exit(2);
  }
  const found = [];
  const dirs = [WORK];
  walk(WORK, (file) => {
    if (file.endsWith("/package.json") && file !== join(WORK, "package.json")) dirs.push(file.slice(0, -"/package.json".length));
  });
  for (const dir of dirs) {
    const pkg = dir === WORK ? rootPkg : readJson(join(dir, "package.json"));
    if (!pkg?.scripts?.test) continue;
    if (WORKSPACE_SCRIPT.test(String(pkg.scripts.test))) continue; // an orchestrator, not a runner
    const runner = runnerFor(dir, pkg, rootPkg);
    if (!runner) continue;
    const files = [];
    walk(dir, (file) => {
      if (TEST_FILE.test(file)) files.push(file);
    });
    let eligible = files;
    if (runner === "nodetest") {
      const patterns = nodeTestPatterns(String(pkg.scripts.test)).filter((p) => /[*?]|\.[cm]?[tj]sx?$/.test(p));
      if (patterns.length) {
        const res = patterns.map(globToRegex);
        eligible = files.filter((f) => res.some((r) => r.test(relative(dir, f))));
      }
    }
    const chosen = eligible.filter((f) => wanted.length === 0 || wantedSet.has(relative(WORK, f)));
    if (chosen.length) found.push({ dir, runner, files: chosen.sort() });
  }
  return found;
}

function crashOf(messages) {
  const text = (messages ?? []).join("\n").replace(ANSI, "");
  const frames = [];
  const re = new RegExp(`(${WORK.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}/[^\\s():]+):(\\d+):\\d+`, "g");
  for (const m of text.matchAll(re)) {
    if (m[1].includes("/node_modules/")) continue;
    frames.push({ path: m[1], lineno: Number(m[2]) });
  }
  let message = text.split("\n").find((l) => l.trim()) ?? "";
  message = message.slice(0, 500);
  if (/exceeded timeout|timed out|timeout of|test timed out/i.test(text)) {
    message = `Timeout (>${TIMEOUT_MS / 1000}.0s) from pytest-timeout: ${message}`;
  }
  const first = frames[0] ?? {};
  return { path: first.path, lineno: first.lineno, message, traceback: frames };
}

const tests = [];
const collectors = [];
let exitcode = 0;

function addJestShaped(raw, dir) {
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
}

function runJestLike(pkg) {
  const raw = join(TMP, `bb-raw-${Math.abs(hash(pkg.dir))}.json`);
  const rels = pkg.files.map((f) => relative(pkg.dir, f));
  let cmd;
  let args;
  if (pkg.runner === "vitest") {
    cmd = binFor(pkg.dir, "vitest");
    args = ["run", "--reporter=json", `--outputFile=${raw}`, `--testTimeout=${TIMEOUT_MS}`, ...rels];
  } else {
    cmd = binFor(pkg.dir, "jest");
    args = ["--json", `--outputFile=${raw}`, "--ci", `--testTimeout=${TIMEOUT_MS}`, ...rels];
  }
  const run = spawnSync(cmd, args, { cwd: pkg.dir, stdio: ["ignore", "inherit", "inherit"] });
  exitcode = Math.max(exitcode, run.status ?? 1);
  try {
    addJestShaped(JSON.parse(readFileSync(raw, "utf8")), pkg.dir);
  } catch {
    console.error(`bb-node-test: ${pkg.runner} wrote no JSON report in ${relative(WORK, pkg.dir) || "."}`);
    exitcode = Math.max(exitcode, 1);
  }
}

function decode(text) {
  return text
    .replace(/&#10;|&#xA;/g, "\n")
    .replace(/&#13;|&#xD;/g, "")
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function attr(tag, name) {
  const m = tag.match(new RegExp(`\\s${name}="([^"]*)"`));
  return m ? decode(m[1]) : "";
}

// node:test's built-in JUnit reporter -> test results for one file.
function addJunit(xml, rel) {
  const suites = [];
  const re = /<testsuite\b[^>]*?(\/)?>|<\/testsuite>|<testcase\b[^>]*?(\/)?>|<\/testcase>|<failure\b[\s\S]*?(?:<\/failure>|\/>)|<error\b[\s\S]*?(?:<\/error>|\/>)|<skipped\b[^>]*\/?>/g;
  let current = null;
  const flush = () => {
    if (current) tests.push(current.test);
    current = null;
  };
  for (const m of xml.matchAll(re)) {
    const tag = m[0];
    if (tag.startsWith("<testsuite")) {
      if (!m[1]) suites.push(attr(tag, "name"));
    } else if (tag === "</testsuite>") {
      suites.pop();
    } else if (tag.startsWith("<testcase")) {
      flush();
      const parts = [...suites, attr(tag, "name")].filter(Boolean);
      current = { test: { nodeid: `${rel}::${parts.join(" ")}`, outcome: "passed" } };
      if (m[2]) flush();
    } else if (tag === "</testcase>") {
      flush();
    } else if (current && (tag.startsWith("<failure") || tag.startsWith("<error"))) {
      current.test.outcome = "failed";
      const body = decode(tag.replace(/^<[^>]*>/, "").replace(/<\/[a-z]+>$/, ""));
      const crash = crashOf([attr(tag, "message"), body]);
      current.test.call = { crash: { path: crash.path, lineno: crash.lineno, message: crash.message }, traceback: crash.traceback };
    } else if (current && tag.startsWith("<skipped")) {
      current.test.outcome = "skipped";
    }
  }
  flush();
}

function runNodeTest(pkg) {
  for (const file of pkg.files) {
    const rel = relative(WORK, file);
    const raw = join(TMP, `bb-junit-${Math.abs(hash(file))}.xml`);
    const run = spawnSync(
      process.execPath,
      ["--test", `--test-timeout=${TIMEOUT_MS}`, "--test-reporter=junit", `--test-reporter-destination=${raw}`, "--test-reporter=spec", "--test-reporter-destination=stdout", file],
      { cwd: pkg.dir, stdio: ["ignore", "inherit", "inherit"] },
    );
    exitcode = Math.max(exitcode, run.status ?? 1);
    const before = tests.length;
    try {
      addJunit(readFileSync(raw, "utf8"), rel);
    } catch {
      /* no report: handled below */
    }
    if (tests.length === before && (run.status ?? 1) !== 0) collectors.push({ nodeid: rel, outcome: "failed" });
  }
}

function hash(text) {
  let h = 0;
  for (const ch of text) h = (h * 31 + ch.charCodeAt(0)) | 0;
  return h;
}

const packages = discoverPackages();
if (packages.length === 0) {
  console.error("bb-node-test: found no test files with a supported runner (vitest, jest or node --test). Install dependencies first.");
  process.exit(2);
}
for (const pkg of packages) {
  if (pkg.runner === "nodetest") runNodeTest(pkg);
  else runJestLike(pkg);
}

mkdirSync(`${WORK}/.bugaboo`, { recursive: true });
writeFileSync(OUT, JSON.stringify({ exitcode, tests, collectors }));
process.exit(exitcode);
