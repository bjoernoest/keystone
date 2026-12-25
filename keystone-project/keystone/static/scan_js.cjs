// Reads JavaScript and TypeScript for keystone.code_index, with the TypeScript compiler. It only parses and
// type-checks: the project's own code is never run.
//
//   stdin   {root, mode: "parse", files: [{path, text?}]}   functions of each file
//           {root, mode: "uses", files: [{path}]}           who uses which function, across all files
//   stdout  JSON; {error} when the compiler cannot be found
"use strict";
const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const root = input.root;

// TypeScript 7 has no compiler API for JavaScript, so version 6 is preferred. Its compatibility package can be
// installed next to 7.
const PACKAGES = ["@typescript/typescript6", "typescript"];
let tooNew = "";

function load() {
  let npmRoot;
  const global = (name) => {
    npmRoot ??= execFileSync(process.platform === "win32" ? "npm.cmd" : "npm", ["root", "-g"],
      { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], shell: process.platform === "win32" }).trim();
    return path.join(npmRoot, name);
  };
  const places = [() => process.env.KEYSTONE_TYPESCRIPT, ...PACKAGES.map((p) => () => require.resolve(p, { paths: [root] })),
    ...PACKAGES.map((p) => () => global(p))];
  for (const place of places) {
    try {
      const ts = require(place());
      if (ts.createProgram && ts.forEachChild) return ts;
      tooNew ||= ts.version || "";
    } catch { /* try the next place */ }
  }
  return null;
}
const ts = load();
if (!ts) {
  const why = tooNew ? `TypeScript ${tooNew} has no compiler API` : "the TypeScript compiler was not found";
  process.stdout.write(JSON.stringify({ error: `${why}; run: npm install --save-dev @typescript/typescript6` }));
  process.exit(0);
}
const K = ts.SyntaxKind;
const squeeze = (s) => s.replace(/\s+/g, " ").trim();

// ---------------------------------------------------------------- functions
const isFunction = (n) => ts.isFunctionDeclaration(n) || ts.isFunctionExpression(n) || ts.isArrowFunction(n) ||
  ts.isMethodDeclaration(n) || ts.isConstructorDeclaration(n) || ts.isGetAccessor(n) || ts.isSetAccessor(n);

function unwrap(n) {
  while (n && (ts.isParenthesizedExpression(n) || ts.isAsExpression(n) || ts.isNonNullExpression(n) ||
    (ts.isSatisfiesExpression && ts.isSatisfiesExpression(n)))) n = n.expression;
  return n;
}

function plainName(n) {
  if (!n) return null;
  if (ts.isIdentifier(n) || ts.isStringLiteral(n) || ts.isNumericLiteral(n) || ts.isPrivateIdentifier(n)) return n.text;
  return null;
}

// The name on the left of `a.b.c = function () {}`; exports and prototype are how it is reached, not what it is called.
function assignedName(n) {
  const parts = [];
  while (ts.isPropertyAccessExpression(n)) { parts.unshift(n.name.text); n = n.expression; }
  if (ts.isIdentifier(n)) parts.unshift(n.text); else if (n.kind !== K.ThisKeyword) return null;
  const all = parts.join(".");
  if (all === "module.exports") return { name: "default", method: false };
  const method = parts.includes("prototype") || n.kind === K.ThisKeyword;
  const own = parts.filter((p, i) => p !== "prototype" && !(i === 0 && p === "exports") && !(i < 2 && all.startsWith("module.exports.")));
  return own.length ? { name: own.join("."), method } : null;
}

// Calls visit(fn, info, declaration) for every function with a name, outer ones first.
function walkFunctions(sf, visit) {
  const named = (fn, scope, name, method, decl) => {
    fn = unwrap(fn);
    if (!fn.body) return;                                                // overload or abstract: no code
    const info = { qual: [...scope.names, name].join("."), method, nested: scope.inFunction && !method, fn };
    visit(fn, info, decl);
    ts.forEachChild(fn, (c) => go(c, { names: [...scope.names, name], inFunction: true, holder: null }));
  };
  const members = (node, scope, name) => {                               // class or object literal called `name`
    const inner = { names: name ? [...scope.names, name] : scope.names, inFunction: scope.inFunction, holder: true };
    ts.forEachChild(node, (c) => go(c, inner));
  };
  const value = (v, scope, name, method, decl) => {
    const u = v && unwrap(v);
    if (u && isFunction(u)) named(u, scope, name, method, decl);
    else if (u && (ts.isObjectLiteralExpression(u) || ts.isClassExpression(u))) members(u, scope, name);
    // const Card = memo(function () {...}), debounce(() => ...): the function goes by the name of the variable
    else if (u && ts.isCallExpression(u) && u.arguments.length && isFunction(unwrap(u.arguments[0])) && !isFunction(unwrap(u.expression))) {
      go(u.expression, scope);
      named(u.arguments[0], scope, name, method, decl);
      u.arguments.slice(1).forEach((a) => go(a, scope));
    } else if (v) go(v, scope);
  };
  function go(n, scope) {
    if (ts.isFunctionDeclaration(n)) return named(n, scope, n.name ? n.name.text : "default", false, n);
    if (ts.isClassDeclaration(n)) return members(n, scope, n.name ? n.name.text : "default");
    if (ts.isMethodDeclaration(n) || ts.isGetAccessor(n) || ts.isSetAccessor(n)) {
      const name = plainName(n.name);
      if (name) return named(n, scope, name, true, n);
    }
    if (ts.isConstructorDeclaration(n)) return named(n, scope, "constructor", true, n);
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer) return value(n.initializer, scope, n.name.text, false, n);
    if ((ts.isPropertyAssignment(n) || ts.isPropertyDeclaration(n)) && n.initializer && plainName(n.name))
      return value(n.initializer, scope, plainName(n.name), true, n);
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === K.EqualsToken && ts.isPropertyAccessExpression(n.left)) {
      const to = assignedName(n.left);
      if (to) return value(n.right, scope, to.name, to.method, n);
    }
    if (ts.isExportAssignment(n)) return value(n.expression, scope, "default", false, n);
    ts.forEachChild(n, (c) => go(c, scope));
  }
  ts.forEachChild(sf, (c) => go(c, { names: [], inFunction: false, holder: null }));
}

// The body as tokens. Local names are numbered in order of appearance and types are left out, so a renamed copy
// matches, also when one of the two is TypeScript.
function tokens(fn) {
  const local = new Set();
  const bind = (n) => { if (ts.isIdentifier(n)) local.add(n.text); else n.elements.forEach((e) => e.name && bind(e.name)); };
  (function find(n) {
    if (ts.isParameter(n) || ts.isVariableDeclaration(n)) bind(n.name);
    else if (n !== fn && ts.isFunctionDeclaration(n) && n.name) local.add(n.name.text);
    ts.forEachChild(n, find);
  })(fn);
  const numbered = new Map();
  const out = [];
  const walk = (n) => {
    n = unwrap(n);
    if (ts.isTypeNode(n) && !ts.isExpressionWithTypeArguments(n) || ts.isTypeParameterDeclaration(n) || ts.isInterfaceDeclaration(n) ||
      ts.isTypeAliasDeclaration(n) || n.kind === K.EmptyStatement || n.kind === K.EndOfFileToken) return;
    if (ts.isIdentifier(n)) {
      const p = n.parent;
      const isLabel = p && (ts.isPropertyAccessExpression(p) && p.name === n || ts.isPropertyAssignment(p) && p.name === n || ts.isMethodDeclaration(p) && p.name === n);
      if (!isLabel && local.has(n.text)) {
        if (!numbered.has(n.text)) numbered.set(n.text, `v${numbered.size}`);
        out.push(numbered.get(n.text));
      } else out.push(n.text);
      return;
    }
    out.push(String(K[n.kind]));
    if (ts.isLiteralExpression(n) || n.kind === K.TemplateHead || n.kind === K.TemplateMiddle || n.kind === K.TemplateTail) out.push(n.text.slice(0, 80));
    if (ts.isJsxText(n)) out.push(squeeze(n.text).slice(0, 80));
    if (ts.isPrefixUnaryExpression(n) || ts.isPostfixUnaryExpression(n)) out.push(String(K[n.operator]));
    ts.forEachChild(n, walk);
  };
  if (ts.isBlock(fn.body)) fn.body.statements.forEach(walk);
  else { out.push("ReturnStatement"); walk(fn.body); }                   // x => y is x => { return y }
  return out;
}

function comment(node) {
  while (node && !ts.isSourceFile(node)) {
    const docs = node.jsDoc;
    if (docs && docs.length) {
      const c = docs[docs.length - 1].comment;
      return squeeze(typeof c === "string" ? c : c ? ts.getTextOfJSDocComment(c) || "" : "").slice(0, 600);
    }
    if (ts.isVariableDeclaration(node) || ts.isVariableDeclarationList(node) || ts.isBinaryExpression(node) || ts.isPropertyAssignment(node)) node = node.parent;
    else return "";
  }
  return "";
}

const kindOf = (f) => ({ ".ts": ts.ScriptKind.TS, ".mts": ts.ScriptKind.TS, ".cts": ts.ScriptKind.TS, ".tsx": ts.ScriptKind.TSX }[path.extname(f)] || ts.ScriptKind.JSX);

function parseFile({ path: rel, text }) {
  if (text === undefined) text = fs.readFileSync(path.join(root, rel), "utf8");
  const sf = ts.createSourceFile(rel, text, ts.ScriptTarget.Latest, true, kindOf(rel));
  if (sf.parseDiagnostics && sf.parseDiagnostics.length) return null;
  const line = (pos) => sf.getLineAndCharacterOfPosition(pos).line + 1;
  const functions = [];
  walkFunctions(sf, (fn, info, decl) => {
    const params = fn.parameters.filter((p) => !(ts.isIdentifier(p.name) && p.name.text === "this"));
    functions.push({
      qual: info.qual, line: line(decl.getStart(sf)), end: line(fn.end), method: info.method, nested: info.nested,
      params: params.map((p) => (ts.isIdentifier(p.name) ? p.name.text : squeeze(p.name.getText(sf)))),
      signature: `(${params.map((p) => squeeze(p.getText(sf))).join(", ")})${fn.type ? `: ${squeeze(fn.type.getText(sf))}` : ""}`.slice(0, 400),
      doc: comment(decl), decorators: ts.isGetAccessor(fn) ? ["property"] : [], tokens: tokens(fn),
    });
  });
  return functions;
}

// ---------------------------------------------------------------- uses
// A package of this repository that another one imports by name is read from its source, not from its build.
function ownPackages(files) {
  const paths = {};
  const dirs = new Set([""]);
  for (const f of files) for (let d = path.dirname(f); d !== "."; d = path.dirname(d)) dirs.add(d);
  const have = new Set(files.map((f) => f.replace(/\.[cm]?[jt]sx?$/, "")));
  for (const d of dirs) {
    let pkg;
    try { pkg = JSON.parse(fs.readFileSync(path.join(root, d, "package.json"), "utf8")); } catch { continue; }
    if (!pkg || typeof pkg.name !== "string") continue;
    const entry = ["src/index", ...[pkg.source, pkg.module, pkg.main, pkg.types].filter((m) => typeof m === "string").flatMap((m) => {
      const bare = path.posix.normalize(m).replace(/(\.d)?\.[cm]?[jt]sx?$/, "");
      return [bare.replace(/^(dist|build|lib|out)\//, "src/"), bare];
    }), "index", "src/main"].map((m) => path.posix.join(d, m)).find((m) => have.has(m));
    if (entry) paths[pkg.name] = [path.join(root, entry)];
    paths[`${pkg.name}/*`] = [path.join(root, d, "*"), path.join(root, d, "src", "*")];
  }
  return paths;
}

function options(files) {
  let given = {};
  const config = ["tsconfig.json", "jsconfig.json"].map((f) => path.join(root, f)).find((f) => fs.existsSync(f));
  if (config) {
    const read = ts.readConfigFile(config, ts.sys.readFile);
    if (read.config) given = ts.parseJsonConfigFileContent({ ...read.config, files: [], include: [] }, ts.sys, root).options;
  }
  return {
    ...given, allowJs: true, checkJs: false, noEmit: true, skipLibCheck: true, composite: false, incremental: false, noLib: false,
    maxNodeModuleJsDepth: 0, target: ts.ScriptTarget.ESNext, module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler, jsx: ts.JsxEmit.Preserve, lib: undefined, rootDir: undefined,
    allowImportingTsExtensions: true, customConditions: undefined, resolvePackageJsonExports: undefined,
    paths: { ...ownPackages(files), ...(given.paths || {}) },
  };
}

function findUses(files) {
  const full = new Map(files.map((f) => [path.resolve(root, f), f]));
  const program = ts.createProgram([...full.keys()], options(files));
  const checker = program.getTypeChecker();
  const sources = program.getSourceFiles().map((sf) => [sf, full.get(path.resolve(sf.fileName))]).filter(([, rel]) => rel);
  const byDecl = new Map();   // declaration -> function
  const byFn = new Map();     // function node -> function
  for (const [sf, rel] of sources) {
    walkFunctions(sf, (fn, info, decl) => {
      const f = { path: rel, qual: info.qual, getter: ts.isGetAccessor(fn) };
      byDecl.set(decl, f); byDecl.set(fn, f); byFn.set(fn, f);
      if (ts.isBinaryExpression(decl)) byDecl.set(decl.left, f);
    });
  }
  const uses = [];

  // {to: [functions]}, {external: true}, or {} when the text does not settle it
  const settle = (symbol) => {
    if (symbol && symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
    const decls = (symbol && symbol.declarations) || [];
    if (!decls.length) return {};
    const to = new Set();
    let open = false;
    for (const d of decls) {
      if (byDecl.has(d)) to.add(byDecl.get(d));
      else if (ts.isClassLike(d)) {
        const make = d.members.find((m) => ts.isConstructorDeclaration(m) && m.body);
        if (make && byDecl.has(make)) to.add(byDecl.get(make));
      } else if (ts.isShorthandPropertyAssignment(d)) {
        const s = settle(checker.getShorthandAssignmentValueSymbol(d));
        (s.to || []).forEach((f) => to.add(f));
      } else if ((ts.isPropertyAssignment(d) || ts.isVariableDeclaration(d)) && d.initializer && ts.isIdentifier(unwrap(d.initializer))) {
        const s = settle(checker.getSymbolAtLocation(unwrap(d.initializer)));   // const save = store
        (s.to || []).forEach((f) => to.add(f));
      } else if (full.has(path.resolve(d.getSourceFile().fileName)) &&
        (ts.isMethodSignature(d) || ts.isPropertySignature(d) || ts.isMethodDeclaration(d) || ts.isParameter(d) || ts.isPropertyDeclaration(d))) {
        open = true;                                                     // an interface of ours: some class implements it
      }
    }
    if (to.size) return { to: [...to] };
    return open ? {} : { external: true };
  };
  // Is this chain rooted in an import from a package we do not have the types of?
  const foreign = (e) => {
    e = unwrap(e);
    while (ts.isPropertyAccessExpression(e) || ts.isCallExpression(e) || ts.isElementAccessExpression(e) || ts.isNewExpression(e)) e = unwrap(e.expression);
    if (!ts.isIdentifier(e)) return false;
    const s = checker.getSymbolAtLocation(e);
    for (let d = s && s.declarations && s.declarations[0]; d && !ts.isSourceFile(d); d = d.parent) {
      const from = ts.isImportDeclaration(d) ? d.moduleSpecifier : ts.isVariableDeclaration(d) && d.initializer && ts.isCallExpression(d.initializer) &&
        d.initializer.expression.getText() === "require" ? d.initializer.arguments[0] : null;
      if (from) return ts.isStringLiteral(from) && !/^[./]/.test(from.text) && !program.getCompilerOptions().paths[from.text];
    }
    return false;
  };

  for (const [sf, rel] of sources) {
    const add = (node, owner, kind, name) => {
      const at = { path: rel, line: sf.getLineAndCharacterOfPosition(name.getStart(sf)).line + 1, owner: owner ? owner.qual : "", kind };
      const { to, external } = settle(checker.getSymbolAtLocation(name));
      if (to) return to.forEach((f) => uses.push({ ...at, to: [f.path, f.qual], certain: to.length === 1 }));
      const member = ts.isPropertyAccessExpression(node);
      if (!external && member && !foreign(node.expression)) uses.push({ ...at, name: name.text, certain: false });
    };
    const go = (n, owner) => {
      if (byFn.has(n)) owner = byFn.get(n);
      if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n) || ts.isTypeNode(n) && !ts.isExpressionWithTypeArguments(n)) return;
      if (ts.isCallExpression(n) || ts.isNewExpression(n) || ts.isTaggedTemplateExpression(n)) {
        const f = unwrap(n.expression || n.tag);
        if (ts.isIdentifier(f)) add(f, owner, "call", f);
        else if (ts.isPropertyAccessExpression(f)) { add(f, owner, "call", f.name); go(f.expression, owner); }
        else go(f, owner);
        ts.forEachChild(n, (c) => { if (c !== n.expression && c !== n.tag) go(c, owner); });
        return;
      }
      if ((ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n))) {
        const t = n.tagName;
        if (ts.isIdentifier(t) && /^[A-Z]/.test(t.text)) add(t, owner, "call", t);
        else if (ts.isPropertyAccessExpression(t)) add(t, owner, "call", t.name);
        go(n.attributes, owner);
        return;
      }
      if (ts.isJsxClosingElement(n)) return;
      if (ts.isPropertyAccessExpression(n)) { add(n, owner, "reference", n.name); go(n.expression, owner); return; }
      if (ts.isShorthandPropertyAssignment(n)) {
        const { to } = settle(checker.getShorthandAssignmentValueSymbol(n));
        (to || []).forEach((f) => uses.push({ path: rel, line: sf.getLineAndCharacterOfPosition(n.getStart(sf)).line + 1, owner: owner ? owner.qual : "", kind: "reference", to: [f.path, f.qual], certain: true }));
        return;
      }
      if (ts.isIdentifier(n)) { if (!(n.parent && n.parent.name === n) && !(ts.isBindingElement(n.parent) && n.parent.propertyName === n)) add(n, owner, "reference", n); return; }
      ts.forEachChild(n, (c) => go(c, owner));
    };
    ts.forEachChild(sf, (c) => go(c, null));
  }
  return uses;
}

if (input.mode === "uses") process.stdout.write(JSON.stringify({ uses: findUses(input.files.map((f) => f.path)) }));
else {
  const out = {};
  for (const f of input.files) { try { out[f.path] = parseFile(f); } catch { out[f.path] = null; } }
  process.stdout.write(JSON.stringify({ files: out }));
}
