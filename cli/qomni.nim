## qomni - Q-OMNISCOPE CLI shell (Nim entry point)
##
## Usage:
##   qomni optimize <input.qasm> [--backend NAME] [--opt-level 0-3]
##                 [--objective NAME] [--engines LIST]
##                 [--no-verify] [--out-dir DIR] [--json]
##   qomni core-info
##   qomni core rank [--objective NAME] [--edges a-b,c-d] [--threads N] <files...>
##   qomni core features <file.qasm> [--edges a-b,c-d]
##
## v0.6 additions:
##   qomni cluster submit <input.qasm> [--nodes N] [--provider NAME] ...
##   qomni cluster status <job_id>
##   qomni cluster cancel <job_id>
##   qomni cluster list
##   qomni cluster workers
##   qomni hardware probe [--backend NAME]
##   qomni hardware monitor [--interval N]
##
## The binary is a thin control shell:
##   * `optimize` forwards to the Python engine (`python -m qomni optimize ...
##     --json`) and renders the report, so the three layers run end to end:
##     Nim CLI -> Python engines -> MQT QCEC.
##   * `core` talks to the Rust core through its C ABI (`libqomni_core`) with
##     no Python in the path at all: real QASM text in, the core's own JSON out.
##
## Build:  nim c -d:release -o:qomni.exe cli/qomni.nim

import std/[dynlib, json, os, osproc, strutils, times]

when defined(windows):
  import std/widestrs

  proc loadLibraryW(path: pointer): pointer {.importc: "LoadLibraryW", stdcall.}

const QomniVersion = "0.6.0"

proc fail(msg: string) {.noreturn.} =
  stderr.writeLine "qomni: " & msg
  quit(2)

type
  QomniBuf {.bycopy.} = object
    data: pointer
    len: csize_t
    cap: csize_t

  QomniCall = proc (src: pointer, size: csize_t): ptr QomniBuf {.cdecl.}
  QomniFree = proc (buf: ptr QomniBuf) {.cdecl.}
  QomniAbi = proc (): uint32 {.cdecl.}

  Options = object
    command: string
    input: string
    backend: string
    optLevel: int
    objective: string
    engines: string
    verify: bool
    outDir: string
    jsonOut: bool
    pythonArgs: seq[string]

  CoreOptions = object
    op: string
    objective: string
    edges: string
    threads: int
    files: seq[string]

# ---------------------------------------------------------------------------
# Rust core (C ABI)
# ---------------------------------------------------------------------------

proc libNames(): seq[string] =
  when defined(windows): @["qomni_core.dll"]
  elif defined(macosx): @["libqomni_core.dylib", "qomni_core.dylib"]
  else: @["libqomni_core.so", "qomni_core.so"]

proc libCandidates(): seq[string] =
  let override = getEnv("QOMNI_CORE_LIB")
  if override.len > 0:
    result.add override
  let exeDir = parentDir(getAppFilename())
  for name in libNames():
    result.add exeDir / name
    result.add getCurrentDir() / name
    result.add getCurrentDir() / "qomni-core" / "target" / "release" / name
    result.add getCurrentDir() / "bin" / name

proc openLibrary(path: string): LibHandle =
  when defined(windows):
    let wide = newWideCString(path)
    cast[LibHandle](loadLibraryW(wide[0].addr))
  else:
    loadLib(path)

proc loadCore(): LibHandle =
  var tried: seq[string]
  for path in libCandidates():
    if not fileExists(path):
      tried.add path
      continue
    let lib = openLibrary(path)
    if lib != nil:
      stderr.writeLine "core: ", path
      return lib
    tried.add path
  fail("cannot load the Rust core library. Build it with " &
       "`cargo build --release` inside qomni-core, or set QOMNI_CORE_LIB.\n" &
       "tried:\n  " & tried.join("\n  "))

proc callCore(lib: LibHandle, request: string): string =
  let call = cast[QomniCall](symAddr(lib, "qomni_call"))
  let free = cast[QomniFree](symAddr(lib, "qomni_free"))
  if call == nil or free == nil:
    fail("library does not export qomni_call/qomni_free")
  if request.len == 0:
    fail("empty request")
  var payload = request
  let buf = call(cast[pointer](payload[0].addr), csize_t(payload.len))
  if buf == nil:
    fail("core returned a null buffer")
  try:
    if buf[].len > 0:
      result = newString(buf[].len)
      copyMem(result[0].addr, buf[].data, buf[].len)
  finally:
    free(buf)

proc coreInfo(): int =
  let lib = loadCore()
  let abi = cast[QomniAbi](symAddr(lib, "qomni_abi_version"))
  if abi == nil:
    fail("library does not export qomni_abi_version")
  if abi() != 2'u32:
    fail("unsupported ABI version " & $abi() & " (expected 2)")
  echo callCore(lib, "op=version\n")
  unloadLib(lib)
  0

proc coreRun(opt: CoreOptions): int =
  if opt.files.len == 0:
    fail(opt.op & " needs at least one .qasm file")
  let lib = loadCore()
  var header = "op=" & opt.op & "\nobjective=" & opt.objective & "\n"
  if opt.edges.len > 0:
    header.add "edges=" & opt.edges & "\n"
  if opt.threads > 0:
    header.add "threads=" & $opt.threads & "\n"
  var body = ""
  for path in opt.files:
    let text = readFile(path)
    body.add "@@label " & path & "\n"
    body.add text
    if not text.endsWith("\n"):
      body.add "\n"
    if opt.op == "features":
      break
  let response = callCore(lib, header & body)
  unloadLib(lib)
  echo response
  let reply = parseJson(response)
  if reply.hasKey("error"): 1 else: 0

# ---------------------------------------------------------------------------
# v0.6 cluster commands
# ---------------------------------------------------------------------------

proc clusterSubmit(inputPath: string, extraArgs: seq[string]): string =
  ## qomni cluster submit <input.qasm> [--nodes N] [--provider NAME]
  let qasm = readFile(inputPath)
  let lib = loadCore()
  let request = "op=cluster_submit\n@@label spec\n" & qasm
  result = callCore(lib, request)
  unloadLib(lib)

proc clusterStatus(jobId: string): string =
  ## qomni cluster status <job_id>
  let lib = loadCore()
  let request = "op=cluster_status\n@@label id\n" & jobId
  result = callCore(lib, request)
  unloadLib(lib)

proc clusterCancel(jobId: string): string =
  "{\"op\":\"cluster_cancel\",\"job_id\":\"" & jobId & "\",\"status\":\"unavailable\",\"error\":\"no cluster coordinator is connected\"}"

proc clusterList(): string =
  "{\"op\":\"cluster_list\",\"status\":\"unavailable\",\"error\":\"no cluster coordinator is connected\"}"

proc clusterWorkers(): string =
  "{\"op\":\"cluster_workers\",\"status\":\"unavailable\",\"error\":\"no cluster coordinator is connected\"}"

# ---------------------------------------------------------------------------
# v0.6 hardware commands
# ---------------------------------------------------------------------------

proc hardwareProbe(backend: string): string =
  ## qomni hardware probe [--backend NAME]
  let lib = loadCore()
  let request = "op=hardware_probe\n@@label backend\n" & backend
  result = callCore(lib, request)
  unloadLib(lib)

proc hardwareMonitor(interval: int) =
  ## qomni hardware monitor [--interval N]
  echo "hardware monitor started (interval=" & $interval & "s)"
  echo "press Ctrl+C to stop"
  while true:
    echo "monitor tick at " & now().format("HH:mm:ss")
    sleep(interval * 1000)

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

proc usage() =
  stdout.write "qomni v" & QomniVersion & " - quantum circuit optimization suite\n\n" &
    "usage:\n" &
    "  qomni optimize <input.qasm> [options]\n" &
    "  qomni core-info\n" &
    "  qomni core rank [--objective NAME] [--edges a-b,c-d] [--threads N] <files...>\n" &
    "  qomni core features <file.qasm> [--edges a-b,c-d]\n" &
    "  qomni cluster submit <input.qasm> [--nodes N] [--provider NAME]\n" &
    "  qomni cluster status <job_id>\n" &
    "  qomni cluster cancel <job_id>\n" &
    "  qomni cluster list\n" &
    "  qomni cluster workers\n" &
    "  qomni hardware probe [--backend NAME]\n" &
    "  qomni hardware monitor [--interval N]\n\n" &
    "options (optimize):\n" &
    "  --backend NAME     Qiskit fake backend (e.g. FakeSherbrooke)\n" &
    "  --opt-level N      Qiskit optimization level 0-3 (default: 3)\n" &
    "  --objective NAME   candidate cost model: balanced|gate|tcount|depth\n" &
    "  --engines LIST     comma separated candidate engines (default: pyzx,quartz)\n" &
    "  --no-verify        skip QCEC equivalence check\n" &
    "  --verify-timeout S per-attempt QCEC timeout in seconds\n" &
    "  --out-dir DIR      write IR/QASM/JSON artifacts\n" &
    "  --json             print raw JSON report from engine\n" &
    "  -h, --help         show this help\n\n" &
    "the Rust core ranks candidates; `core-info` proves the C ABI link.\n"

proc parseCoreArgs(args: seq[string]): CoreOptions =
  result = CoreOptions(op: "rank", objective: "balanced", edges: "",
                       threads: 0, files: @[])
  var i = 0
  if args.len > 0:
    result.op = args[0]
    inc i
  while i < args.len:
    case args[i]
    of "-h", "--help":
      usage()
      quit(0)
    of "--objective":
      inc i
      if i >= args.len: fail("--objective requires a value")
      result.objective = args[i]
    of "--edges":
      inc i
      if i >= args.len: fail("--edges requires a value")
      result.edges = args[i]
    of "--threads":
      inc i
      if i >= args.len: fail("--threads requires a value")
      result.threads = parseInt(args[i])
    else:
      result.files.add args[i]
    inc i

proc parseArgs(): Options =
  result = Options(command: "", input: "", backend: "",
                   optLevel: 3, objective: "balanced", engines: "",
                   verify: true, outDir: "",
                   jsonOut: false, pythonArgs: @[])
  var args = commandLineParams()
  if args.len == 0:
    usage()
    quit(2)
  result.command = args[0]
  args.delete(0)

  var i = 0
  while i < args.len:
    case args[i]
    of "-h", "--help":
      usage()
      quit(0)
    of "--backend":
      inc i
      if i >= args.len: fail("--backend requires a value")
      result.backend = args[i]
      result.pythonArgs.add "--backend"
      result.pythonArgs.add args[i]
    of "--opt-level":
      inc i
      if i >= args.len: fail("--opt-level requires a value")
      result.optLevel = parseInt(args[i])
      result.pythonArgs.add "--opt-level"
      result.pythonArgs.add args[i]
    of "--objective":
      inc i
      if i >= args.len: fail("--objective requires a value")
      result.objective = args[i]
      result.pythonArgs.add "--objective"
      result.pythonArgs.add args[i]
    of "--engines":
      inc i
      if i >= args.len: fail("--engines requires a value")
      result.engines = args[i]
      result.pythonArgs.add "--engines"
      result.pythonArgs.add args[i]
    of "--eqsat-iters", "--solver", "--max-t", "--max-depth",
       "--max-gates", "--max-two-qubit", "--max-swaps", "--topology",
       "--lean":
      let flag = args[i]
      if flag == "--topology" or flag == "--lean":
        result.pythonArgs.add flag
      else:
        inc i
        if i >= args.len: fail(flag & " requires a value")
        result.pythonArgs.add flag
        result.pythonArgs.add args[i]
    of "--no-verify":
      result.verify = false
      result.pythonArgs.add "--no-verify"
    of "--verify-timeout":
      inc i
      if i >= args.len: fail("--verify-timeout requires a value")
      result.pythonArgs.add "--verify-timeout"
      result.pythonArgs.add args[i]
    of "--out-dir":
      inc i
      if i >= args.len: fail("--out-dir requires a value")
      result.outDir = args[i]
      result.pythonArgs.add "--out-dir"
      result.pythonArgs.add args[i]
    of "--json":
      result.jsonOut = true
      result.pythonArgs.add "--json"
    else:
      if result.input.len == 0:
        result.input = args[i]
      else:
        fail("unexpected argument: " & args[i])
    inc i

# ---------------------------------------------------------------------------
# Python engine forwarding (optimize)
# ---------------------------------------------------------------------------

proc findPython(): string =
  for exe in ["python", "python3", "py"]:
    try:
      let p = execShellCmd(exe & " --version")
      discard p
      return exe
    except OSError:
      discard
  fail("python interpreter not found on PATH")

proc runEngine(opt: Options): tuple[code: int, output: string] =
  let py = findPython()
  var cmd = py & " -m qomni " & opt.command & " " & quoteShell(opt.input)
  for a in opt.pythonArgs:
    cmd.add " " & quoteShell(a)
  if not cmd.contains("--json"):
    cmd.add " --json"
  let res = execCmdEx(cmd)
  (res.exitCode, res.output)

proc numOr(node: JsonNode, key: string, fallback: float): float =
  if node.hasKey(key):
    case node[key].kind
    of JFloat: return node[key].getFloat()
    of JInt: return float(node[key].getInt())
    else: return fallback
  fallback

proc pctStr(x: float): string =
  let sign = if x >= 0: "+" else: ""
  sign & formatFloat(x, ffDecimal, 2) & "%"

proc coreLine(rep: JsonNode): string =
  if rep.hasKey("core"):
    let core = rep["core"]
    if core.hasKey("engine") and core["engine"].getStr() == "rust":
      var s = "rust (" & core["version"].getStr()
      if core.hasKey("threads"):
        s.add ", " & $core["threads"].getInt() & " threads"
      return s & ")"
    if core.hasKey("reason"):
      return "python (fallback: " & core["reason"].getStr() & ")"
  "python"

proc renderReport(jsonText: string) =
  let rep = parseJson(jsonText)
  let status = rep["status"].getStr()
  echo "qomni v", rep["version"].getStr(), " - ", status
  echo "input: ", rep["input"].getStr()
  if rep.hasKey("objective"):
    echo "objective: ", rep["objective"].getStr()
  echo "core: ", coreLine(rep)
  echo ""
  echo "stages:"
  for s in rep["stages"]:
    let st = s["status"].getStr()
    let name = s["stage"].getStr()
    var detail = ""
    if s.hasKey("detail"): detail = s["detail"].getStr()
    elif s.hasKey("reason"): detail = s["reason"].getStr()
    elif s.hasKey("error"): detail = s["error"].getStr()
    let ms = numOr(s, "elapsed_ms", 0.0)
    echo "  [", st.align(7, ' '), "] ", name.align(8, ' '),
         " ", formatFloat(ms, ffDecimal, 2).align(8, ' '), " ms",
         (if detail.len > 0: " - " & detail else: "")
    if s.hasKey("engines"):
      for e in s["engines"]:
        var sub = ""
        if e.hasKey("detail"): sub = e["detail"].getStr()
        elif e.hasKey("reason"): sub = e["reason"].getStr()
        elif e.hasKey("error"): sub = e["error"].getStr()
        echo "            . ", e["stage"].getStr().align(10, ' '),
             " ", e["status"].getStr().align(8, ' '), " ", sub

  if rep.hasKey("candidates"):
    echo ""
    echo "candidates (cost ascending):"
    let selected = if rep.hasKey("selected"): rep["selected"].getStr() else: ""
    for c in rep["candidates"]:
      let mark = if c["label"].getStr() == selected: "*" else: " "
      let route = int(numOr(c, "routing", 0.0))
      echo " ", mark, " ", c["label"].getStr().align(28, ' '),
           " cost=", formatFloat(c["cost"].getFloat(), ffDecimal, 2).align(8, ' '),
           " gates=", $c["gates"].getInt(),
           " T=", $c["t_count"].getInt(),
           " depth=", $c["depth"].getInt(),
           " route=", $route

  if rep.hasKey("metrics"):
    let m = rep["metrics"]
    echo ""
    echo "metrics:"
    echo "  gates:     ", m["gates_before"].getInt(), " -> ",
         m["gates_after"].getInt(), " (",
         pctStr(m["gate_reduction_pct"].getFloat()), ")"
    if m.hasKey("t_count_before"):
      echo "  T-count:   ", m["t_count_before"].getInt(), " -> ",
           m["t_count_after"].getInt()
    echo "  depth:     ", m["depth_before"].getInt(), " -> ",
         m["depth_after"].getInt()
    echo "  two-qubit: ", m["two_qubit_before"].getInt(), " -> ",
         m["two_qubit_after"].getInt()
    if m.hasKey("compiled"):
      echo "  compiled:  ", m["compiled"]["gates"].getInt(), " gates, depth ",
           m["compiled"]["depth"].getInt(),
           " (backend basis; transpile may expand gates)"

  if rep.hasKey("verification"):
    let v = rep["verification"]
    echo "verification: ", v["status"].getStr(),
         " (", v["method"].getStr(), ")"
    if v.hasKey("equivalence"):
      echo "  verdict: ", v["equivalence"].getStr()

  if rep.hasKey("artifacts"):
    for k, v in rep["artifacts"]:
      if v.getStr().len > 0:
        echo "artifact ", k, ": ", v.getStr()

when isMainModule:
  let args = commandLineParams()
  if args.len == 0:
    usage()
    quit(2)
  case args[0]
  of "core-info":
    quit(coreInfo())
  of "core":
    let opts = parseCoreArgs(args[1 .. ^1])
    quit(coreRun(opts))
  of "cluster":
    if args.len < 2:
      fail("cluster requires a subcommand: submit|status|cancel|list|workers")
    let sub = args[1]
    case sub
    of "submit":
      if args.len < 3:
        fail("cluster submit requires <input.qasm>")
      echo clusterSubmit(args[2], args[3..^1])
    of "status":
      if args.len < 3:
        fail("cluster status requires <job_id>")
      echo clusterStatus(args[2])
    of "cancel":
      if args.len < 3:
        fail("cluster cancel requires <job_id>")
      echo clusterCancel(args[2])
    of "list":
      echo clusterList()
    of "workers":
      echo clusterWorkers()
    else:
      fail("unknown cluster subcommand: " & sub)
  of "hardware":
    if args.len < 2:
      fail("hardware requires a subcommand: probe|monitor")
    let sub = args[1]
    case sub
    of "probe":
      let backend = if args.len >= 3: args[2] else: "mock"
      echo hardwareProbe(backend)
    of "monitor":
      let interval = if args.len >= 3: parseInt(args[2]) else: 30
      hardwareMonitor(interval)
    else:
      fail("unknown hardware subcommand: " & sub)
  of "optimize":
    let opt = parseArgs()
    if opt.input.len == 0:
      fail("optimize requires an input .qasm file")
    let (code, outJson) = runEngine(opt)
    if code != 0:
      stderr.write outJson
      quit(code)
    if opt.jsonOut:
      stdout.write outJson
    else:
      try:
        renderReport(outJson)
      except JsonParsingError, FieldDefect:
        stdout.write outJson
  else:
    fail("unknown command: " & args[0])