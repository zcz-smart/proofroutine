"""Exercise the installed release through two genuine, independent Codex CLI MCP sessions."""
from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Queue
from shutil import which
import subprocess
import sys
from threading import Thread
from time import monotonic, perf_counter
from zipfile import ZipFile


TOOLS = ("process_delivery","review_candidate","explain_delivery")
SERVER = "experience"
PHASES = ("practice","reuse")
DISABLED = ("hooks","shell_tool","shell_snapshot","apps","plugins","multi_agent","multi_agent_v2","memories",
            "sleep_tool","tool_suggest","browser_use","in_app_browser","mcp_lazy_stdio_startup")
UNSUPPORTED_ITEM = {"command_execution","file_change","web_search","collab_tool_call"}


def compact(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"))


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def archive_identity(archive,package):
    """Bind this report to the ZIP bytes actually unpacked for the installation."""
    with ZipFile(archive) as zipped:
        files=[member for member in zipped.infolist() if not member.is_dir()]
        names={member.filename for member in files}
        if len(names)!=len(files):
            raise ValueError("Release ZIP repeats a file")
        for member in files:
            local=(package/member.filename).resolve()
            if not local.is_relative_to(package) or not local.is_file() or zipped.read(member)!=local.read_bytes():
                raise ValueError("Unpacked release differs from the ZIP: "+member.filename)
    return {"name":archive.name,"files":len(files),"sha256":sha256(archive.read_bytes()).hexdigest()}


def mcp_command(python,work):
    return [str(python),"-B","-E","-m","release_v1.server","--workspace",str(work)]


def cli_config(command,package):
    return {
        f"mcp_servers.{SERVER}.command":command[0],
        f"mcp_servers.{SERVER}.args":command[1:],
        f"mcp_servers.{SERVER}.cwd":str(package),
        f"mcp_servers.{SERVER}.startup_timeout_sec":25,
        f"mcp_servers.{SERVER}.tool_timeout_sec":45,
        f"mcp_servers.{SERVER}.required":True,
        f"mcp_servers.{SERVER}.enabled_tools":list(TOOLS),
        f"mcp_servers.{SERVER}.tools.process_delivery.approval_mode":"approve",
        f"mcp_servers.{SERVER}.tools.review_candidate.approval_mode":"approve",
        f"mcp_servers.{SERVER}.tools.explain_delivery.approval_mode":"approve",
        "approval_policy":"never",
        "web_search":"disabled",
        "project_doc_max_bytes":0,
    }


def config_flags(config):
    return [token for key,value in config.items() for token in ("-c",key+"="+compact(value))]


def client_env():
    environment=os.environ.copy()
    environment.pop("CODEX_APP_TOOLS_PIPE_PATH",None)
    return environment


def mcp_catalog(command,package,log_path):
    """Verify stdio discovery locally before connecting a model."""
    with log_path.open("wb") as err:
        child=subprocess.Popen(command,cwd=package,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),env=client_env())
        data=Queue()
        def receive():
            for line in child.stdout:
                data.put(line)
            data.put(None)
        thread=Thread(target=receive,daemon=True)
        thread.start()
        try:
            limit=monotonic()+25
            def emit(message):
                child.stdin.write((compact({"jsonrpc":"2.0",**message})+"\n").encode("utf-8"))
                child.stdin.flush()
            def wait(request_id):
                while True:
                    try:
                        line=data.get(timeout=max(0,limit-monotonic()))
                    except Empty:
                        raise TimeoutError("MCP server did not answer within 25 seconds") from None
                    if line is None:
                        raise RuntimeError("MCP server closed stdio; see mcp-preflight.stderr.txt")
                    response=json.loads(line)
                    if response.get("id")==request_id:
                        if "error" in response:
                            raise RuntimeError(str(response["error"]))
                        return response["result"]
            emit({"method":"initialize","id":1,"params":{"protocolVersion":"2025-06-18","capabilities":{},
                  "clientInfo":{"name":"experience-release-preflight","version":"1"}}})
            ready=wait(1)
            emit({"method":"notifications/initialized"})
            emit({"method":"tools/list","id":2})
            result=wait(2)
            available={tool["name"]:tool["inputSchema"] for tool in result["tools"]}
            if set(TOOLS)-available.keys():
                raise ValueError("Release MCP tools missing from catalog")
            return {"server":ready.get("serverInfo"),"protocol":ready["protocolVersion"],"tools":available}
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def calls_to_make(phase,businesses):
    plan=[]
    for domain,business in businesses.items():
        root={"domain":domain,"business":business}
        if phase=="practice":
            plan.extend((("process_delivery",{**root,"delivery":"practice"}),
                         ("review_candidate",{**root,"candidate_id":"practice","review_delivery":"review"})))
        else:
            plan.extend((("process_delivery",{**root,"delivery":"reuse"}),
                         ("explain_delivery",{**root,"delivery":"reuse"})))
    return plan


def prompt(phase,businesses):
    work=calls_to_make(phase,businesses)
    tasks="\n".join(f"{pos}. {tool} {compact(args)}" for pos,(tool,args) in enumerate(work,1))
    return ("Run this release acceptance test with the connected experience MCP server. "
            "Use its tools for every action. Execute the following calls once each in order, "
            "using exactly the values shown. Wait for each successful result before proceeding. "
            "End the turn with a short result.\n"+tasks+"\n")


def result_body(value):
    body=value.get("structuredContent",value.get("structured_content"))
    if isinstance(body,dict):
        return body
    for part in value.get("content",[]):
        if part.get("type")=="text":
            try:
                body=json.loads(part["text"])
            except (KeyError,TypeError,ValueError):
                continue
            if isinstance(body,dict):
                return body
    raise ValueError("MCP returned no structured JSON result")


def audit(phase,businesses,events):
    thread=[]
    completed=[]
    usage=[]
    notices=[]
    for event in events:
        kind=event.get("type")
        item=event.get("item",{})
        if item.get("type") in UNSUPPORTED_ITEM:
            raise ValueError("Unexpected non-MCP action: "+item["type"])
        if kind=="error" and event.get("message","").startswith("Reconnecting..."):
            notices.append(event["message"])
        elif kind in {"turn.failed","error"}:
            raise ValueError("Codex did not complete the turn: "+compact(event))
        if kind=="thread.started":
            thread.append(event["thread_id"])
        elif kind=="turn.completed":
            usage.append(event.get("usage",{}))
        elif kind=="item.completed" and item.get("type")=="mcp_tool_call":
            if item.get("server")!=SERVER or item.get("status")!="completed":
                raise ValueError("Unexpected / failed MCP invocation")
            result=item["result"]
            if result.get("isError",result.get("is_error",False)):
                raise ValueError("Release MCP invocation returned an error")
            completed.append({"tool":item["tool"],"input":item["arguments"],"result":result_body(result)})
    if len(thread)!=1 or len(usage)!=1:
        raise ValueError("Expected one genuine completed Codex CLI thread")
    expected=calls_to_make(phase,businesses)
    requests=[(call["tool"],call["input"]) for call in completed]
    def ordered(row):
        return row[0],row[1]["domain"]
    if sorted(requests,key=ordered)!=sorted(expected,key=ordered):
        raise ValueError("Release MCP calls differed from requested calls")
    reviewed=set()
    accepted=set()
    reused=set()
    server_pids=set()
    for call in completed:
        output=call["result"]
        domain=call["input"]["domain"]
        pid=output.get("server_pid")
        if type(pid) is not int or pid<=0:
            raise ValueError("Release MCP result did not expose a valid local server PID")
        server_pids.add(pid)
        if call["tool"]=="review_candidate":
            if domain not in accepted or output.get("status")!="verified" or output.get("card_id")!="practice":
                raise ValueError("Unverified release card")
            reviewed.add(domain)
        elif phase=="practice":
            if output.get("status")!="accepted" or output.get("candidate_id")!="practice":
                raise ValueError("Practice did not propose the expected release card")
            accepted.add(domain)
        elif call["tool"]=="process_delivery":
            if output.get("status")!="accepted" or output.get("decision",{}).get("used_card")!="practice":
                raise ValueError("The new Codex process did not reuse the verified card")
            reused.add(domain)
        elif (domain not in reused or output.get("status")!="found" or
              output.get("delivery",{}).get("decision",{}).get("used_card")!="practice"):
            raise ValueError("The release explanation did not reference the reused card")
    if phase=="practice" and reviewed!=businesses.keys():
        raise ValueError("Not every release card was reviewed")
    if len(server_pids)!=1:
        raise ValueError("Multiple release MCP servers handled one Codex phase")
    return {"thread_id":thread[0],"server_pid":server_pids.pop(),
            "usage":usage[0],"mcp":completed,"non_mcp_actions":0,"reconnection_notices":notices}


def exec_phase(codex,phase,businesses,package,config,output,model,*,https):
    args=[codex,"exec","--ignore-user-config","--ignore-rules","--ephemeral",
          "--skip-git-repo-check","--sandbox","read-only","--json","--color","never",
          "--cd",str(package),"--enable","skip_host_skill_discovery"]
    args.extend(token for name in DISABLED for token in ("--disable",name))
    args.extend(config_flags(config))
    if model:
        args.extend(("--model",model))
    if https:
        args.extend(config_flags({"model_provider":"experience_release_https",
                    "model_providers.experience_release_https.name":"OpenAI",
                    "model_providers.experience_release_https.requires_openai_auth":True,
                    "model_providers.experience_release_https.supports_websockets":False}))
    started=perf_counter()
    stdout=output/(phase+".jsonl")
    with stdout.open("wb") as events,(output/(phase+".stderr.txt")).open("wb") as errors:
        process=subprocess.run([*args,"-"],input=prompt(phase,businesses).encode("utf-8"),stdout=events,
                               stderr=errors,timeout=240,env=client_env(),cwd=package,
                               creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if process.returncode:
        raise RuntimeError(f"Codex {phase} exited {process.returncode}; see {stdout.name} and {phase}.stderr.txt")
    seen=[json.loads(line) for line in stdout.read_bytes().splitlines() if line.strip()]
    return {**audit(phase,businesses,seen),"seconds":perf_counter()-started,"sha256":sha256(stdout.read_bytes()).hexdigest()}


def transport_failed_before_work(output,phase):
    """Allow one HTTPS provider retry only when no customer operation could have run."""
    trace=output/(phase+".jsonl")
    stderr=output/(phase+".stderr.txt")
    if not trace.is_file() or not stderr.is_file():
        return False
    try:
        events=[json.loads(line) for line in trace.read_bytes().splitlines() if line.strip()]
    except ValueError:
        return False
    if any(row.get("item",{}).get("type") in (UNSUPPORTED_ITEM|{"mcp_tool_call"}) for row in events):
        return False
    log=(stderr.read_text(encoding="utf-8",errors="replace")+"\n"+trace.read_text(encoding="utf-8",errors="replace")).lower()
    return any(marker in log for marker in ("websocket connection","error sending request","connection closed",
                  "websocket protocol","stream disconnected","sending request for url","connection reset"))


def verify_products(phase,trace,package,work,python):
    verifier=package/"examples"/"verify.py"
    if not verifier.is_file():
        verifier=package/"release_v1"/"examples"/"verify.py"
    report={}
    for call in trace["mcp"]:
        if call["tool"]!="process_delivery":
            continue
        domain=call["input"]["domain"]
        name=phase+".csv" if domain=="csv" else phase
        expected=(Path("outbox")/domain/name).as_posix()
        if call["result"].get("output")!=expected or call["result"].get("replay"):
            raise ValueError("The release did not publish a new product to its expected path")
        checked=subprocess.run([str(python),"-B","-E",str(verifier),domain,phase,str(work/expected)],
                               cwd=package,capture_output=True,check=True,encoding="utf-8",timeout=30)
        value=json.loads(checked.stdout)
        if not value["ok"]:
            raise ValueError("The packaged verifier rejected the released output")
        report[domain]={"path":expected,"verified":value}
    return report


def launch(args):
    package=args.package.resolve(strict=True)
    work=args.workspace.resolve(strict=True)
    output=args.output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("The evidence directory must be empty")
    output.mkdir(parents=True,exist_ok=True)
    python=Path(args.python).resolve(strict=True)
    command=mcp_command(python,work)
    codex=which(args.codex)
    if not codex:
        raise ValueError("Codex CLI was not found")
    ver=subprocess.run([codex,"--version"],check=True,capture_output=True,encoding="utf-8").stdout.strip()
    login=subprocess.run([codex,"login","status"],capture_output=True,encoding="utf-8")
    engine=mcp_catalog(command,package,output/"mcp-preflight.stderr.txt")
    config=cli_config(command,package)
    metadata={"codex":ver,"login":login.returncode==0,"model":args.model,"forced_https":args.https,
              "catalog":engine,"server_configuration":config}
    if args.archive is not None:
        metadata["archive"]=archive_identity(args.archive,package)
    overrides={key:value for key,value in config.items() if key.startswith(f"mcp_servers.{SERVER}.")}
    inspection=subprocess.run([codex,"mcp",*config_flags(overrides),"get",SERVER,"--json"],
                              capture_output=True,check=True,encoding="utf-8",env=client_env(),cwd=package)
    registered=json.loads(inspection.stdout)
    wire=registered["transport"]
    if (registered["enabled"] is not True or wire["type"]!="stdio"
            or [wire["command"],*wire["args"]]!=command or Path(wire["cwd"])!=package):
        raise ValueError("Codex CLI could not resolve the packaged MCP command")
    metadata["codex_registration"]=registered
    write(output/"preflight.json",metadata)
    if args.preflight_only:
        print("Codex and local release stdio catalog available")
        return
    if login.returncode:
        raise RuntimeError("Codex requires an active login")
    businesses={"csv":args.csv_business,"filing":args.filing_business}
    results={}
    https=args.https
    for phase in PHASES:
        try:
            results[phase]=exec_phase(codex,phase,businesses,package,config,output,args.model,https=https)
        except (RuntimeError,subprocess.TimeoutExpired):
            if https or not transport_failed_before_work(output,phase):
                raise
            for suffix in (".jsonl",".stderr.txt"):
                (output/(phase+suffix)).rename(output/(phase+"-native-attempt"+suffix))
            https=True
            results[phase]=exec_phase(codex,phase,businesses,package,config,output,args.model,https=True)
            results[phase]["transport_retry_before_operations"]=True
        results[phase]["forced_https"]=https
        results[phase]["products"]=verify_products(phase,results[phase],package,work,python)
        write(output/(phase+"-audit.json"),results[phase])
    if results["practice"]["thread_id"]==results["reuse"]["thread_id"]:
        raise ValueError("Expected independent Codex processes and threads")
    if results["practice"]["server_pid"]==results["reuse"]["server_pid"]:
        raise ValueError("Expected a fresh release MCP server process after restart")
    write(output/"audit.json",{"environment":metadata,"phases":results,"independent_threads":True,
                               "restarted_server":True,"passed":True})
    print("Verified real Codex CLI skill learning and reuse across two independent processes")


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--package",type=Path,required=True)
    parser.add_argument("--archive",type=Path,help="Original ZIP used to create --package")
    parser.add_argument("--workspace",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--python",default=sys.executable)
    parser.add_argument("--codex",default="codex")
    parser.add_argument("--model")
    parser.add_argument("--https",action="store_true")
    parser.add_argument("--csv-business",default="demo")
    parser.add_argument("--filing-business",default="demo")
    parser.add_argument("--preflight-only",action="store_true")
    launch(parser.parse_args())
