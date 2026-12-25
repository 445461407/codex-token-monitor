# SPDX-License-Identifier: MIT
# Copyright (c) 2026 445461407 (https://github.com/445461407/codex-token-monitor)
from __future__ import annotations
import argparse, collections, datetime as dt, json, os, pathlib, queue, sqlite3, threading, time, re
from dataclasses import dataclass, field

HOME=pathlib.Path(os.environ.get("CODEX_HOME", str(pathlib.Path.home()/".codex")))
FIELDS=("input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens","cache_write_input_tokens")
ZERO=(0,)*len(FIELDS)
def usage(d):
    if not isinstance(d,dict) or not all(k in d for k in FIELDS[:3]): return None
    try: u=tuple(int(d.get(k,0)) for k in FIELDS)
    except (ValueError,TypeError): return None
    if min(u)<0 or u[1]>u[0] or u[3]>u[2]: return None
    return u
def plus(a,b): return tuple(x+y for x,y in zip(a,b))
def minus(a,b):
    d=tuple(x-y for x,y in zip(a,b))
    return d if min(d)>=0 and d[1]<=d[0] and d[3]<=d[2] else None
def total(u): return None if u is None else u[0]+u[2]
def cache(u): return "—" if not u or not u[0] else f"{100*u[1]/u[0]:.2f}%"
def fmt(n): return "—" if n is None else f"{n:,}"
def seconds_union(intervals):
    end=None; result=0
    for a,b in sorted(intervals):
        if b<=a:continue
        if end is None or a>=end:result+=b-a;end=b
        elif b>end:result+=b-end;end=b
    return result/1000
def duration_text(s):
    if s is None:return "—"
    if s>=60:return f"{int(s//60)}分{int(s%60)}秒"
    return f"{s:.1f}秒"
def stats(turns):
    turns=list(turns)
    model_s=sum(seconds_union(t.model_intervals.values()) for t in turns)
    tool_s=sum(seconds_union(t.tool_intervals.values()) for t in turns)
    times=[t.ttft for t in turns if t.ttft is not None]
    # Keep numerator to turns that have both usage and model timing.
    out=sum(t.result()[0][2] for t in turns if t.result()[0] and seconds_union(t.model_intervals.values())>0)
    return dict(turns=len(turns),requests=sum(len(t.seen) if t.has_modern else t.old_requests for t in turns),
                model_s=model_s,tool_s=tool_s, ttft=(sum(times)/len(times) if times else None),
                tps=(out/model_s if model_s>0 else None),timed=len(times))
def local(t):
    try: return dt.datetime.fromisoformat(t.replace("Z","+00:00")).astimezone().strftime("%m-%d %H:%M:%S")
    except (ValueError,AttributeError): return "—"

@dataclass
class Turn:
    key:str
    start:str
    last:str=""
    ended:str=""
    status:str="执行中"
    duration:float|None=None
    modern:tuple=ZERO
    old:tuple=ZERO
    seen:set=field(default_factory=set)
    has_modern:bool=False
    has_old:bool=False
    modern_snapshot:tuple|None=None
    model:set=field(default_factory=set)
    root_id:str=""
    configured_model:str=""
    effort:str=""
    tier:str=""
    start_settings:dict=field(default_factory=dict)
    response_groups:dict=field(default_factory=dict)
    legacy_groups:dict=field(default_factory=dict)
    def assignment(self,actual=None):
        model=actual or self.configured_model or "未记录"
        matches=not actual or actual==self.configured_model
        return (model,self.effort if matches else "",self.tier if matches else "",not bool(actual))
    def add_legacy_group(self,u):
        key=self.assignment()
        n,old=self.legacy_groups.get(key,(0,ZERO))
        self.legacy_groups[key]=(n+1,plus(old,u))
    incomplete:bool=False
    legacy_uncertain:bool=False
    old_requests:int=0
    prompt:str=""
    number:int=0
    ttft:float|None=None
    model_intervals:dict=field(default_factory=dict)
    tool_intervals:dict=field(default_factory=dict)
    def result(self):
        if self.has_modern:
            # Never add the legacy carrier to the modern carrier: both describe the same responses.
            if self.modern_snapshot is not None and self.modern_snapshot!=self.modern:
                return self.modern,"用量记录不一致"
            return self.modern,"本轮统计 · 已去重" if not self.incomplete else "日志记录不完整"
        if self.has_old: return self.old,"历史日志差值（待核实）" if self.incomplete or self.legacy_uncertain else "历史日志差值"
        return None,"暂无用量记录"
    def row(self,session):
        u,source=self.result()
        return dict(id=session.id+"|"+self.key, session=session.id, project=session.project, start=self.start,last=self.last or self.start, number=self.number, prompt=self.prompt,
                    status=self.status, duration=self.duration, usage=u, source=source, model=" / ".join(sorted(self.model)) or "—",
                    cumulative=session.cumulative(), cumulative_note=session.cumulative_note(), turn_stats=stats([self]), session_stats=session.stats_snapshot)

class Session:
    def __init__(self,path):
        self.path=path;self.offset=0;self.id=path.stem;self.project="";self.turns={};self.active=None
        self.modern_total=None;self.old_total=None;self.modern_stamp="";self.old_stamp=""
        self.errors=0;self.stats_snapshot={};self.settings={}
    def cumulative(self): return self.modern_total if self.modern_total is not None else self.old_total
    def cumulative_note(self):
        if self.modern_total is not None:
            return "会话累计用量（最新日志）" + ("（部分旧版记录可能尚未同步）" if self.old_stamp>self.modern_stamp and any(t.has_old and not t.has_modern and t.last>=self.modern_stamp for t in self.turns.values()) else "")
        return "会话累计用量（历史日志）" if self.old_total is not None else "暂无累计用量记录"
    def event(self,e):
        p=e.get("payload"); stamp=e.get("timestamp") or ""
        if not isinstance(p,dict): return
        typ=e.get("type"); k=p.get("type")
        if typ=="session_meta":
            self.id=str(p.get("id") or self.id)
            self.project=pathlib.Path(p.get("cwd") or "").name
        elif typ=="event_msg" and k=="thread_settings_applied":
            d=p.get("thread_settings") or {}
            if isinstance(d,dict):
                self.settings={key:d.get(key) for key in ("model","reasoning_effort","service_tier")}
        elif typ=="turn_context":
            tid=p.get("turn_id")
            t=self.turns.get(tid)
            if t:
                t.configured_model=p.get("model") or t.configured_model
                t.effort=p.get("effort") or p.get("reasoning_effort") or t.effort
                d=t.start_settings
                t.tier=p.get("service_tier") or (d.get("service_tier") if d.get("model")==t.configured_model and d.get("reasoning_effort")==t.effort else "") or ""
        elif typ=="event_msg" and k=="task_started":
            tid=p.get("turn_id")
            if not tid: return
            if self.active and self.active.key!=tid and self.active.status=="执行中":
                self.active.status="轮次记录不完整";self.active.incomplete=True
            self.active=self.turns.setdefault(tid,Turn(tid,stamp,number=len(self.turns)+1))
            self.active.root_id=p.get("root_turn_id") or tid
            self.active.start_settings=self.settings.copy()
            self.active.configured_model=self.settings.get("model") or ""
            self.active.effort=self.settings.get("reasoning_effort") or ""
            self.active.tier=self.settings.get("service_tier") or ""
        elif typ=="token_usage_record":
            tid=p.get("turn_id"); rid=p.get("response_id"); u=usage(p.get("usage"))
            th=usage(p.get("thread_token_usage"))
            if th is not None: self.modern_total=th;self.modern_stamp=stamp
            if not tid or not rid or u is None: return
            t=self.turns.get(tid)
            if t is None:
                t=Turn(tid,stamp,incomplete=True,number=len(self.turns)+1);self.turns[tid]=t
            if rid in t.seen: return
            t.seen.add(rid);t.has_modern=True;t.modern=plus(t.modern,u);t.last=stamp
            snap=usage(p.get("turn_token_usage"))
            if snap is not None: t.modern_snapshot=snap
            model=p.get("model")
            if isinstance(model,str):t.model.add(model)
            t.root_id=p.get("root_turn_id") or t.root_id or tid
            t.response_groups[rid]=(t.assignment(model),u)
        elif typ=="event_msg" and k=="token_count":
            info=p.get("info") or {}
            if not isinstance(info,dict):return
            new=usage(info.get("total_token_usage")); one=usage(info.get("last_token_usage"))
            if new is None:return
            prev=self.old_total;self.old_total=new;self.old_stamp=stamp
            if self.active:
                if prev==new: return
                d=minus(new,prev) if prev is not None else one
                if d is None:
                    self.active.legacy_uncertain=True;d=one
                # The first legacy event only has a reliable per-response count, not a whole thread delta.
                if d is not None:
                    self.active.has_old=True;self.active.old=plus(self.active.old,d);self.active.last=stamp;self.active.old_requests+=1;self.active.add_legacy_group(d)
        elif typ=="event_msg" and k=="item_completed":
            t=self.turns.get(p.get("turn_id")); item=p.get("item") or {}
            if not t or not isinstance(item,dict): return
            if item.get("type")=="UserMessage":
                texts=[x.get("text","") for x in (item.get("content") or []) if isinstance(x,dict) and x.get("type")=="text" and isinstance(x.get("text"),str)]
                preview=" ".join(" ".join(texts).split())
                # Display only a short local preview, and mask common credential formats.
                preview=re.sub(r'(?i)\b(?:sk|sk-proj|sk-ant)-[A-Za-z0-9_-]{12,}',"[已隐藏密钥]",preview)
                if preview:
                    if not t.prompt:t.prompt=preview[:180]+("…" if len(preview)>180 else "")
                elif not t.prompt:t.prompt="（图片或非文本消息）"
                return
            a,b=p.get("started_at_ms"),p.get("completed_at_ms")
            if not isinstance(a,(int,float)) or not isinstance(b,(int,float)) or b<=a:return
            kind=item.get("type"); ident=item.get("id") or (kind,a,b)
            if kind in ("Reasoning","AgentMessage"):t.model_intervals[ident]=(a,b)
            elif kind in ("CommandExecution","McpToolCall","Extension","ImageView","CollabAgentToolCall","WebSearch","FileChange","DynamicToolCall"):t.tool_intervals[ident]=(a,b)
        elif typ=="event_msg" and k in ("task_complete","turn_aborted"):
            tid=p.get("turn_id")
            if not tid:return
            t=self.turns.get(tid)
            if t is None:return
            t.ended=stamp;t.last=stamp;t.status="已完成" if k=="task_complete" else "已中止"
            try:t.duration=float(p.get("duration_ms"))/1000
            except (ValueError,TypeError):pass
            try:t.ttft=float(p.get("time_to_first_token_ms"))/1000
            except (ValueError,TypeError):pass
            if self.active is t:self.active=None
    def scan(self):
        st=self.path.stat()
        if st.st_size<self.offset:
            self.__init__(self.path)
        with self.path.open("rb") as f:
            f.seek(self.offset)
            while True:
                line=f.readline()
                if not line or not line.endswith(b"\n"):break
                self.offset=f.tell()
                # Only parse event/usage metadata and a bounded local user-message preview; never retain assistant bodies.
                if not any(x in line for x in (b'"session_meta"',b'"token_usage_record"',b'"turn_context"',b'"thread_settings_applied"',b'"item_completed"',b'"task_started"',b'"task_complete"',b'"turn_aborted"',b'"token_count"')):continue
                try:self.event(json.loads(line))
                except (ValueError,TypeError,AttributeError,KeyError):self.errors+=1
        self.stats_snapshot=stats(self.turns.values())
        return self

def titles(ids,home=HOME):
    if not ids:return {}
    try:
        uri=(home/"state_5.sqlite").as_uri()+"?mode=ro"
        with sqlite3.connect(uri,uri=True,timeout=.3) as c:
            c.execute("PRAGMA query_only=ON")
            query="SELECT id,COALESCE(NULLIF(name,''),NULLIF(title,''),'') FROM threads WHERE id IN ("+",".join("?" for _ in ids)+")"
            return {i:(t or "") for i,t in c.execute(query,list(ids))}
    except (sqlite3.Error,OSError,ValueError):return {}

EFFORT_NAMES={"minimal":"极低","low":"低","medium":"中","high":"高","xhigh":"极高","max":"最高","ultra":"超高","persistent":"持续模式","none":"无","default":"默认"}
TIER_NAMES={"default":"普通","priority":"快速","fast":"快速","flex":"灵活","ultrafast":"超快","auto":"自动"}
def effort_name(e):return EFFORT_NAMES.get(e,e or "未记录")
def tier_name(e):return TIER_NAMES.get(e,e or "未记录")
def model_name(m):
    if m.startswith("gpt-"):
        return "GPT-"+m[4:].replace("-astra"," Astra").replace("-sol"," Sol")
    return m
def aggregate_usage(turns):
    turns=list(turns);modern_keys={t.key for t in turns if t.has_modern}
    seen=set();old_seen=set();out=ZERO;has=False
    for t in turns:
        if t.has_modern:
            for rid,(_,u) in t.response_groups.items():
                if rid in seen:continue
                seen.add(rid);out=plus(out,u);has=True
        elif t.has_old and t.key not in modern_keys and t.key not in old_seen:
            old_seen.add(t.key);out=plus(out,t.old);has=True
    return out if has else None
def aggregate_stats(direct,children):
    direct=list(direct);children=list(children)
    unique={t.key:t for t in direct+children}
    result=stats(unique.values())
    result["main_turns"]=len({t.key for t in direct})
    result["child_turns"]=len({t.key for t in children}-{t.key for t in direct})
    return result
def session_scope(session,linked):
    direct=list(session.turns.values())
    verified=aggregate_usage(direct)
    cumulative=session.cumulative()
    all_children=list({t.key:t for t in linked}.values())
    if not all_children:
        return cumulative,aggregate_stats(direct,[]),"会话累计用量（未发现可关联子代理用量）"
    combined=aggregate_usage(direct+all_children)
    if cumulative==verified and combined is not None:
        return combined,aggregate_stats(direct,all_children),f"当前会话 {fmt(total(cumulative))} + 关联子代理 {fmt(total(combined)-total(cumulative))}"
    return combined,aggregate_stats(direct,all_children),"已记录轮次合计（原会话累计口径未核实，不含不可核验历史）"
def distributions(turn,children=()):
    groups={};seen=set()
    def add(key,count,u,child):
        if key not in groups:groups[key]=[0,ZERO,0,0]
        d=groups[key];d[0]+=count;d[1]=plus(d[1],u);d[2 if not child else 3]+=count
    for t,child in [(turn,False)]+[(x,True) for x in children]:
        if t.has_modern:
            for rid,(key,u) in t.response_groups.items():
                if rid in seen:continue
                seen.add(rid);add(key,1,u,child)
        else:
            for key,(n,u) in t.legacy_groups.items():add(key,n,u,child)
    result=[]
    for (m,e,sp,inferred),(n,u,main,child) in groups.items():
        result.append(dict(model=model_name(m),effort=effort_name(e),speed=tier_name(sp),inferred=inferred,requests=n,tokens=total(u),direct=main,child=child))
    return sorted(result,key=lambda r:(r["tokens"],r["requests"]),reverse=True)
def config_summary(t,dist):
    if len(dist)==1:
        r=dist[0];return f"{r['model']} · {r['effort']} · {r['speed']}"
    if len(dist)>1:return f"{len(dist)} 种模型／配置组合"
    return f"{model_name(t.configured_model or '未记录')} · {effort_name(t.effort)} · {tier_name(t.tier)}"
def is_child_file(path):
    try:
        with path.open("rb") as f:
            first=json.loads(f.readline())
        source=(first.get("payload") or {}).get("source")
        return isinstance(source,dict) and "subagent" in source
    except (OSError,ValueError,TypeError,AttributeError):return False

def recent_files(home,limit=16):
    root=home/"sessions"
    pairs=[]
    for p in root.rglob("*.jsonl"):
        try:pairs.append((p.stat().st_mtime,p))
        except OSError:pass
    pairs.sort(reverse=True)
    return [p for _,p in pairs[:limit]]

class Monitor:
    def __init__(self,home=HOME,limit=16):
        self.home=home;self.limit=limit;self.sessions={};self.child_file_cache={}
    def refresh(self):
        all_paths=recent_files(self.home,None);paths=all_paths[:self.limit];errors=0
        for path in all_paths:
            if path not in self.child_file_cache: self.child_file_cache[path]=is_child_file(path)
        scan_paths=list(dict.fromkeys(paths+[p for p in all_paths if self.child_file_cache.get(p)]))
        for p in scan_paths:
            try:
                if p not in self.sessions:self.sessions[p]=Session(p)
                self.sessions[p].scan()
            except OSError: errors+=1
        for p in list(self.sessions):
            if p not in scan_paths:del self.sessions[p]
        sessions=[self.sessions[p] for p in paths if p in self.sessions]
        labels=titles({s.id for s in sessions},self.home);rows=[]
        children=collections.defaultdict(list)
        for session in self.sessions.values():
            for t in session.turns.values():
                if t.root_id and t.root_id!=t.key:children[t.root_id].append(t)
        for session in sessions:
            first=next((turn.prompt for turn in session.turns.values() if turn.prompt),"")
            name=labels.get(session.id) or (first[:42]+("…" if len(first)>42 else "")) or f"{session.project or '未命名会话'} · {session.id[-8:]}"
            all_linked=[child for turn in session.turns.values() for child in children.get(turn.key,[])]
            scoped_cumulative,scoped_stats,scoped_note=session_scope(session,all_linked)
            for turn in session.turns.values():
                r=turn.row(session);r["title"]=name
                own=distributions(turn);linked=children.get(turn.key,[])
                r["own_distribution"]=own;r["combined_distribution"]=distributions(turn,linked)
                r["config"]=config_summary(turn,own)
                r["linked_agents"]=len({t.key for t in linked})
                r["scoped_usage"]=aggregate_usage([turn]+linked)
                r["scoped_cumulative"]=scoped_cumulative
                r["scoped_turn_stats"]=aggregate_stats([turn],linked)
                r["scoped_session_stats"]=scoped_stats
                r["scoped_cumulative_note"]=scoped_note
                rows.append(r)
            errors+=session.errors
        rows.sort(key=lambda r:r["start"],reverse=True)
        # Limit display per session, not globally; otherwise long sessions hide other conversations.
        counts=collections.Counter();visible=[]
        for r in rows:
            if counts[r["session"]]<300:visible.append(r);counts[r["session"]]+=1
        return visible,len(scan_paths),errors

def self_test():
    import tempfile
    def d(i,c,o,r=0):return dict(zip(FIELDS,(i,c,o,r,0)))
    def ev(kind,**p):return {"type":"event_msg","timestamp":"2026-12-25T00:00:00Z","payload":{"type":kind,**p}}
    def rec(t,r,u,th,tu):return {"type":"token_usage_record","timestamp":"2026-12-25T00:00:00Z","payload":{"turn_id":t,"response_id":r,"usage":u,"thread_token_usage":th,"turn_token_usage":tu}}
    def old(u,th):return ev("token_count",info={"last_token_usage":u,"total_token_usage":th})
    a,b=d(100,80,10,3),d(200,100,20,8)
    both=d(300,180,30,11);base=d(1000,900,100);c1=d(1100,980,110,3);c2=d(1300,1080,130,11)
    with tempfile.TemporaryDirectory() as tmp:
        p=pathlib.Path(tmp)/"test.jsonl"
        events=[old(base,base),ev("task_started",turn_id="a"),rec("a","r1",a,c1,a),old(a,c1),rec("a","r1",a,c1,a),old(a,c1),rec("a","r2",b,c2,both),old(b,c2),ev("task_complete",turn_id="a",duration_ms=2000),ev("task_started",turn_id="b"),old(a,d(1400,1160,140,14)),old(a,d(1400,1160,140,14)),ev("turn_aborted",turn_id="b")]
        p.write_bytes(b"".join((json.dumps(e)+"\n").encode() for e in events))
        s=Session(p).scan()
        assert s.turns["a"].result()[0]==(300,180,30,11,0)
        assert s.turns["a"].status=="已完成"
        assert s.turns["a"].number==1 and s.turns["b"].number==2
        s.event(ev("item_completed",turn_id="a",item={"type":"UserMessage","content":[{"type":"text","text":"synthetic question"}]}))
        assert s.turns["a"].prompt=="synthetic question"
        assert cache(s.turns["a"].result()[0])=="60.00%"
        assert s.turns["b"].result()[0]==(100,80,10,3,0)
        assert s.turns["b"].status=="已中止"
        assert s.cumulative()==usage(c2)
        s.scan();assert s.turns["a"].modern==usage(both)
        extra=json.dumps(ev("task_started",turn_id="c")).encode()
        with p.open("ab") as f:f.write(extra[:10])
        s.scan();assert "c" not in s.turns
        with p.open("ab") as f:f.write(extra[10:]+b"\n")
        s.scan();assert "c" in s.turns
        assert total(s.turns["c"].result()[0]) is None
        assert seconds_union([(1000,3000),(2000,4000),(6000,7000)])==4
        s.turns["a"].model_intervals["x"]=(1000,3000)
        assert stats([s.turns["a"]])["tps"]==15
        t=Turn("root","t",configured_model="gpt-6.3-astra",effort="medium",tier="default",has_modern=True)
        t.response_groups={"r1":(t.assignment("gpt-6.3-astra"),usage(a))}
        child=Turn("child","t",configured_model="gpt-6.2-sol",effort="high",tier="priority",has_modern=True,root_id="root")
        child.response_groups={"r2":(child.assignment("gpt-6.2-sol"),usage(b))}
        combo=distributions(t,[child,child])
        assert len(combo)==2 and sum(x["tokens"] for x in combo)==330 and sum(x["requests"] for x in combo)==2
        assert combo[0]["child"]==1 and combo[0]["effort"]=="高" and combo[0]["speed"]=="快速"
        assert distributions(t)[0]["effort"]=="中"
        assert total(aggregate_usage([t,child,child]))==330
        assert aggregate_stats([t],[child,child])["child_turns"]==1
        class Sample:
            turns={"root":t}
            def cumulative(self):return usage(a)
        assert total(session_scope(Sample(),[child])[0])==330
        class Unverified(Sample):
            def cumulative(self):return usage(c2)
        cv,_,note=session_scope(Unverified(),[child])
        assert total(cv)==330 and "未核实" in note
        assert t.assignment("other")[1]==""
    print("PASS: dual carrier dedup, two turns, cache math, cumulative, incremental partial line, aborted/no usage, interval union, TPS")

def gui(home,smoke=False):
    import tkinter as tk
    from tkinter import ttk
    import native_tray as nt
    tray_commands=queue.Queue()
    tray=nt.NativeTray(tray_commands,pathlib.Path(__file__).with_name("monitor.ico"),smoke)
    tray.ready.wait(3)
    tray_ok=tray.registered
    BG="#15171b"; PANEL="#1c1f25"; CARD="#242831"; LINE="#353a47"; TEXT="#eef0f5"; MUTED="#a0a7b5"; ACC="#74d7b2"; BLUE="#adc0ff"; SELECT="#34425d"
    root=tk.Tk();root.withdraw();root.title("Codex Token 监控");root.configure(bg=BG)
    root.overrideredirect(tray_ok)
    try:root.iconbitmap(str(pathlib.Path(__file__).with_name("monitor.ico")))
    except tk.TclError:pass
    work=nt.work_area() or (0,0,root.winfo_screenwidth(),root.winfo_screenheight())
    wx,wy,ww,wh=work
    width=min(1560,ww-70);height=min(1040,wh-60)
    root.geometry(f"{max(900,width)}x{max(620,height)}+{max(0,wx+(ww-width)//2)}+{max(0,wy+(wh-height)//2)}");root.minsize(700,490)
    root.update_idletasks()
    def dark_chrome():
        if os.name!="nt":return
        try:
            import ctypes
            from ctypes import wintypes
            parent=ctypes.windll.user32.GetParent;parent.argtypes=[wintypes.HWND];parent.restype=wintypes.HWND
            hwnd=parent(root.winfo_id()) or root.winfo_id()
            api=ctypes.windll.dwmapi.DwmSetWindowAttribute
            api.argtypes=[wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD]
            for attr,val in ((20,1),(33,2)):
                v=ctypes.c_int(val);api(hwnd,attr,ctypes.byref(v),ctypes.sizeof(v))
        except Exception:pass
    root.after(100,dark_chrome)
    style=ttk.Style(root);style.theme_use("clam")
    style.configure("Treeview",background=PANEL,fieldbackground=PANEL,foreground=TEXT,borderwidth=0,rowheight=34,font=("Microsoft YaHei UI",10))
    style.configure("Treeview.Heading",background=CARD,foreground=MUTED,borderwidth=0,font=("Microsoft YaHei UI",9,"bold"),padding=6)
    style.map("Treeview",background=[("selected",SELECT)],foreground=[("selected",TEXT)])
    style.map("Treeview.Heading",background=[("active",SELECT)])
    style.configure("Vertical.TScrollbar",background=LINE,troughcolor=PANEL,bordercolor=PANEL,arrowcolor=MUTED)
    family="Microsoft YaHei UI"
    def label(parent,text="",size=10,color=TEXT,bold=False,bg=None,**kw):
        return tk.Label(parent,text=text,fg=color,bg=bg or parent.cget("bg"),font=(family,size,"bold" if bold else "normal"),anchor="w",**kw)
    def block(parent,bg=CARD,padx=16,pady=12):return tk.Frame(parent,bg=bg,padx=padx,pady=pady,highlightthickness=1,highlightbackground=LINE)
    def button(parent,text,command,primary=False):
        bg="#33445c" if primary else PANEL
        b=tk.Button(parent,text=text,command=command,fg=TEXT,bg=bg,activeforeground=TEXT,activebackground=SELECT,relief="flat",borderwidth=0,padx=10,pady=5,cursor="hand2",font=(family,9,"bold"),highlightthickness=0)
        return b
    def icon_image(kind):
        im=tk.PhotoImage(master=root,width=20,height=20)
        def rect(x0,y0,x1,y1):im.put(TEXT,to=(x0,y0,x1,y1))
        if kind=="max":
            rect(4,4,16,6);rect(4,14,16,16);rect(4,6,6,14);rect(14,6,16,14)
        elif kind=="restore":
            rect(7,3,17,5);rect(15,5,17,13);rect(3,7,14,9);rect(3,16,14,18);rect(3,9,5,16);rect(12,9,14,16)
        elif kind=="tray":
            rect(4,14,16,16);rect(9,3,11,11);rect(7,8,9,10);rect(11,8,13,10);rect(9,11,11,13)
        elif kind=="floating":
            rect(3,4,17,6);rect(3,6,5,15);rect(3,15,9,17);rect(15,6,17,9)
            rect(9,9,18,11);rect(9,16,18,18);rect(9,11,11,16);rect(16,11,18,16)
        return im
    icons={kind:icon_image(kind) for kind in ("max","restore","tray","floating")}
    def icon_button(parent,kind,desc,command,primary=False):
        bg="#33445c" if primary else PANEL
        tip={"job":None,"window":None}
        def clear_tip(event=None):
            if tip["job"] is not None:
                try:root.after_cancel(tip["job"])
                except tk.TclError:pass
                tip["job"]=None
            if tip["window"] is not None:
                try:tip["window"].destroy()
                except tk.TclError:pass
                tip["window"]=None
        def show_tip():
            tip["job"]=None
            if not b.winfo_ismapped():return
            w=tk.Toplevel(root);w.overrideredirect(True);w.attributes("-topmost",True)
            w.configure(bg=LINE)
            label(w,desc,9,TEXT,bg=CARD,padx=8,pady=5).pack(padx=1,pady=1)
            w.update_idletasks()
            x=min(b.winfo_rootx(),root.winfo_screenwidth()-w.winfo_reqwidth()-6)
            y=b.winfo_rooty()+b.winfo_height()+5
            if y+w.winfo_reqheight()>root.winfo_screenheight():y=b.winfo_rooty()-w.winfo_reqheight()-5
            w.geometry(f"+{max(0,x)}+{max(0,y)}");tip["window"]=w
        def enter(event):
            clear_tip();b.configure(bg=SELECT);tip["job"]=root.after(400,show_tip)
        def leave(event):
            clear_tip();b.configure(bg=bg)
        def run():clear_tip();command()
        b=tk.Button(parent,image=icons[kind],width=33,height=28,command=run,bg=bg,
                    activebackground=SELECT,borderwidth=0,relief="flat",highlightthickness=1,highlightbackground=LINE,
                    highlightcolor=BLUE,cursor="hand2",takefocus=True)
        b.bind("<Enter>",enter);b.bind("<Leave>",leave);b.bind("<Destroy>",clear_tip)
        b.bind("<ButtonPress-1>",lambda e:clear_tip(),add="+")
        return b
    def check(parent,text,var,command=None):
        return tk.Checkbutton(parent,text=text,variable=var,command=command,bg=BG,fg=MUTED,selectcolor=CARD,activebackground=BG,activeforeground=TEXT,font=(family,10),highlightthickness=0)
    header=tk.Frame(root,bg=BG,padx=18,pady=12);header.pack(fill="x")
    brand=label(header,"◈  CODEX",14,BLUE,True);brand.pack(side="left")
    heading=label(header,"  /  Token 用量分析",12,MUTED);heading.pack(side="left",padx=8)
    window_controls=tk.Frame(header,bg=BG);window_controls.pack(side="right",padx=(12,0))
    top=tk.BooleanVar(value=False);follow=tk.BooleanVar(value=True);compact=tk.BooleanVar(value=False)
    check(header,"置顶",top,lambda:root.attributes("-topmost",bool(top.get()))).pack(side="right")
    check(header,"跟随最新执行轮次",follow).pack(side="right",padx=6)
    body=tk.Frame(root,bg=BG,padx=18);body.pack(fill="both",expand=True)
    side=block(body,PANEL,12,12);side.pack(side="left",fill="y",padx=(0,12))
    label(side,"会话列表",13,TEXT,True).pack(fill="x")
    label(side,"按最近执行时间排序",9,MUTED).pack(fill="x",pady=(3,10))
    sl=tk.Listbox(side,width=31,selectmode="browse",exportselection=False,activestyle="none",bg=PANEL,fg=TEXT,selectbackground=SELECT,selectforeground=TEXT,borderwidth=0,highlightthickness=0,font=(family,10),height=20)
    sl.pack(fill="both",expand=True)
    label(side,"选择会话以查看对应轮次",9,MUTED,wraplength=220).pack(fill="x",pady=(10,0))
    main=tk.Frame(body,bg=BG);main.pack(side="left",fill="both",expand=True)
    context=block(main,PANEL,14,10);context.pack(fill="x",pady=(0,10))
    session_name=label(context,"正在加载会话…",16,TEXT,True,wraplength=800);session_name.pack(fill="x")
    session_meta=label(context,"—",9,MUTED);session_meta.pack(fill="x",pady=(2,3))
    config_line=tk.Frame(context,bg=PANEL);config_line.pack(fill="x",pady=(2,3))
    config_label=label(config_line,"模型与推理配置：—",10,ACC,True);config_label.pack(side="left",fill="x",expand=True)
    include_agents=tk.BooleanVar(value=True)
    scope_switch=check(config_line,"包含可关联子代理",include_agents)
    scope_switch.configure(bg=PANEL,activebackground=PANEL);scope_switch.pack(side="right",padx=(10,0))
    prompt_label=label(context,"暂无轮次数据",11,BLUE,True,justify="left",wraplength=780);prompt_label.pack(fill="x",pady=(3,0))
    cards=tk.Frame(main,bg=BG);cards.pack(fill="x")
    cards.columnconfigure(0,weight=1,uniform="metrics");cards.columnconfigure(1,weight=1,uniform="metrics")
    metrics=[];metric_titles=[]
    names=("缓存命中","未缓存输入 Token","缓存读取 Token","缓存写入 Token","输出 Token","推理 Token（输出子集）")
    for i,title in enumerate(("本轮 Token 用量（当前会话）","会话累计 Token 用量")):
        c=block(cards,CARD,16,9);c.grid(row=0,column=i,sticky="ew",padx=(0,5) if i==0 else (5,0))
        mt=label(c,title,11,MUTED,True);mt.pack(fill="x");metric_titles.append(mt)
        h=label(c,"—",22,TEXT,True);h.pack(fill="x",pady=(3,8))
        tk.Frame(c,bg=LINE,height=1).pack(fill="x",pady=(0,5))
        vals=[]
        for j,n in enumerate(names):
            row=tk.Frame(c,bg=CARD);row.pack(fill="x",pady=0)
            label(row,n,10,MUTED).pack(side="left")
            v=label(row,"—",10,ACC if j==0 else TEXT,j==0);v.pack(side="right");vals.append(v)
        foot=label(c,"—",8,MUTED,wraplength=330);foot.pack(fill="x",pady=(7,0))
        metrics.append((h,vals,foot))
    statcards=tk.Frame(main,bg=BG);statcards.pack(fill="x",pady=10)
    statcards.columnconfigure(0,weight=1,uniform="stats");statcards.columnconfigure(1,weight=1,uniform="stats")
    stat_labels=[];stat_titles=[]
    for i,title in enumerate(("本轮执行统计（当前会话）","会话执行统计")):
        box=block(statcards,CARD,14,8);box.grid(row=0,column=i,sticky="ew",padx=(0,5) if i==0 else (5,0))
        line=tk.Frame(box,bg=CARD);line.pack(fill="x")
        st=label(line,title,10,MUTED,True);st.pack(side="left");stat_titles.append(st)
        count=label(line,"—",10,TEXT,True);count.pack(side="right")
        grid=tk.Frame(box,bg=CARD);grid.pack(fill="x",pady=(7,0))
        for col in (0,2):grid.columnconfigure(col,weight=0,minsize=100)
        for col in (1,3):grid.columnconfigure(col,weight=1,uniform="stat_value")
        values=[]
        for j,name in enumerate(("模型耗时","工具调用耗时","首 Token 平均延迟","输出速率")):
            rr,cc=divmod(j,2);cc*=2
            label(grid,name,10,MUTED).grid(row=rr,column=cc,sticky="w",pady=2,padx=(12 if cc else 0,4))
            val=label(grid,"—",10,TEXT,True);val.configure(anchor="e")
            val.grid(row=rr,column=cc+1,sticky="ew",pady=2,padx=(0,5));values.append(val)
        stat_labels.append((count,values))
    history=block(main,PANEL,10,8);history.pack(fill="both",expand=True)
    titlebar=tk.Frame(history,bg=PANEL);titlebar.pack(fill="x",pady=(0,6))
    history_title=label(titlebar,"轮次明细",11,TEXT,True);history_title.pack(side="left")
    tab_controls=tk.Frame(titlebar,bg=PANEL);tab_controls.pack(side="right")
    history_view=tk.Frame(history,bg=PANEL);history_view.pack(fill="both",expand=True)
    dist_view=tk.Frame(history,bg=PANEL)
    dist_toolbar=tk.Frame(dist_view,bg=PANEL);dist_toolbar.pack(fill="x",pady=(0,5))
    dist_caption=label(dist_toolbar,"按日志所载请求与 Token 计算",9,MUTED);dist_caption.pack(side="left")
    # The scope selector is global, not tied to this tab.
    dist_columns=("model","effort","speed","requests","tokens","scope")
    dist_table=ttk.Treeview(dist_view,columns=dist_columns,show="headings",height=4,selectmode="none")
    for col,title,w in zip(dist_columns,("模型","推理档位（配置）","速度模式","请求次数／占比","Token 用量／占比","当前／子代理请求"),(150,100,75,125,135,120)):
        dist_table.heading(col,text=title);dist_table.column(col,width=w,minwidth=65,anchor="w" if col=="model" else "center",stretch=col in ("model","tokens"))
    label(dist_view,"档位、速度为日志配置；模型缺失时使用配置值（标注），仅统计可归属的子代理。",8,MUTED).pack(side="bottom",fill="x",pady=(3,0))
    dist_table.pack(side="left",fill="both",expand=True)
    dist_scroll=ttk.Scrollbar(dist_view,orient="vertical",command=dist_table.yview);dist_scroll.pack(side="right",fill="y");dist_table.configure(yscrollcommand=dist_scroll.set)
    def show_distribution():
        history_title.configure(text="本轮模型与配置分布");history_view.pack_forget();dist_view.pack(fill="both",expand=True);dist_btn.configure(bg=SELECT);history_btn.configure(bg=PANEL)
    def show_history():
        history_title.configure(text="轮次明细");dist_view.pack_forget();history_view.pack(fill="both",expand=True);history_btn.configure(bg=SELECT);dist_btn.configure(bg=PANEL)
    dist_btn=button(tab_controls,"模型与配置分布",show_distribution);dist_btn.pack(side="right",padx=2)
    history_btn=button(tab_controls,"轮次明细",show_history);history_btn.pack(side="right",padx=2);history_btn.configure(bg=SELECT)
    columns=("time","round","prompt","config","state","total","cache")
    table=ttk.Treeview(history_view,columns=columns,show="headings",selectmode="browse",height=6)
    for col,title,w in zip(columns,("开始时间","轮次","用户消息摘要","模型／档位／速度","执行状态","Token 用量","缓存命中率"),(100,50,210,210,70,100,85)):
        table.heading(col,text=title);table.column(col,width=w,minwidth=45,stretch=col=="prompt",anchor="w" if col in ("time","prompt") else "center")
    table.pack(side="left",fill="both",expand=True)
    scroll=ttk.Scrollbar(history_view,orient="vertical",command=table.yview);scroll.pack(side="right",fill="y");table.configure(yscrollcommand=scroll.set)
    footer=tk.Frame(root,bg=BG,padx=18,pady=8);footer.pack(side="bottom",fill="x",before=body)
    grip=label(footer,"◢",11,MUTED);grip.configure(cursor="size_nw_se");grip.pack(side="right",padx=(8,0))
    status=label(footer,"正在加载本地日志…",9,ACC);status.pack(side="left")
    label(footer,"本地日志只读 · 代理耗时为累计值（可含并行），输出速率为估算值 · 非订阅额度",9,MUTED).pack(side="right")
    # The floating model monitor is a lightweight borderless window; restoring returns to the same selection.
    floating=False; saved_geometry=None; drag=[0,0]; maximized=False; normal_geometry=None
    mini=tk.Frame(root,bg=CARD,highlightthickness=1,highlightbackground=LINE,padx=13,pady=9)
    mini_head=tk.Frame(mini,bg=CARD);mini_head.pack(fill="x")
    mini_title=label(mini_head,"● CODEX  ·  等待日志",10,BLUE,True);mini_title.pack(side="left",fill="x",expand=True)
    mini_body=tk.Frame(mini,bg=CARD);mini_body.pack(fill="x",pady=(8,0))
    mini_body.columnconfigure(0,weight=1,uniform="mini");mini_body.columnconfigure(1,weight=1,uniform="mini")
    mini_values=[]
    for ix,name in enumerate(("本轮","会话累计")):
        cell=tk.Frame(mini_body,bg=CARD);cell.grid(row=0,column=ix,sticky="ew",padx=(0,8))
        label(cell,name,9,MUTED).pack(fill="x")
        val=label(cell,"—",15,TEXT,True);val.pack(fill="x",pady=(1,0))
        mini_values.append(val)
    mini_note=label(mini,"实时日志 · 输出速率 —",9,ACC);mini_note.pack(fill="x",pady=(6,0))
    def shortnum(n):
        if n is None:return "—"
        if n>=1_000_000:return f"{n/1_000_000:.2f}M"
        if n>=1000:return f"{n/1000:.1f}K"
        return str(n)
    def expand():
        nonlocal floating
        if not floating:return
        floating=False;mini.pack_forget();root.overrideredirect(bool(tray.registered))
        root.attributes("-topmost",bool(top.get()));root.minsize(700,490)
        header.pack(fill="x");footer.pack(side="bottom",fill="x");body.pack(fill="both",expand=True)
        root.geometry(saved_geometry or f"{max(900,width)}x{max(620,height)}")
        root.after(80,dark_chrome)
    def float_mode():
        nonlocal floating,saved_geometry
        if floating:return
        root.update_idletasks();saved_geometry=root.geometry();floating=True
        header.pack_forget();body.pack_forget();footer.pack_forget()
        root.minsize(420,118);root.overrideredirect(True);root.attributes("-topmost",True)
        x=max(0,root.winfo_screenwidth()-490);y=max(0,root.winfo_screenheight()-220)
        mini.pack(fill="both",expand=True);root.update_idletasks()
        needed_w=max(460,mini.winfo_reqwidth()+2);needed_h=max(132,mini.winfo_reqheight()+2)
        root.geometry(f"{needed_w}x{needed_h}+{max(0,root.winfo_screenwidth()-needed_w-24)}+{max(0,root.winfo_screenheight()-needed_h-70)}")
    def hide():
        if tray.registered:
            root.withdraw()
        else:
            if floating:expand()
            root.overrideredirect(False);root.after(40,root.iconify)
    def reveal(mode="full"):
        root.deiconify()
        if mode=="full":
            if floating:expand()
            root.overrideredirect(bool(tray.registered))
        elif not floating:float_mode()
        root.update_idletasks()
        root.attributes("-topmost",True);root.lift()
        try:root.focus_force()
        except tk.TclError:pass
        def release_topmost():
            if root.winfo_exists():root.attributes("-topmost",True if floating else bool(top.get()))
        root.after(100,release_topmost)
    def maximize():
        nonlocal maximized,normal_geometry
        if floating:return
        if maximized:
            maximized=False;root.geometry(normal_geometry or f"{width}x{height}")
            max_button.configure(image=icons["max"])
        else:
            normal_geometry=root.geometry();maximized=True
            x,y,w,h=nt.work_area() or work
            root.geometry(f"{w}x{h}+{max(0,x)}+{max(0,y)}")
            max_button.configure(image=icons["restore"])
    win_drag=[0,0];resize_start=[0,0,0,0]
    def full_down(event):
        if not floating and not maximized:win_drag[:]=[event.x_root-root.winfo_x(),event.y_root-root.winfo_y()]
    def full_move(event):
        if not floating and not maximized:
            x=max(0,min(root.winfo_screenwidth()-180,event.x_root-win_drag[0]))
            y=max(0,min(root.winfo_screenheight()-55,event.y_root-win_drag[1]))
            root.geometry(f"+{x}+{y}")
    for widget in (header,brand,heading):
        widget.bind("<ButtonPress-1>",full_down);widget.bind("<B1-Motion>",full_move)
        widget.bind("<Double-Button-1>",lambda e:maximize())
        widget.configure(cursor="arrow")
    def resize_down(event):
        resize_start[:]=[event.x_root,event.y_root,root.winfo_width(),root.winfo_height()]
    def resize_move(event):
        if maximized or floating:return
        x,y,w,h=resize_start
        root.geometry(f"{max(700,w+event.x_root-x)}x{max(490,h+event.y_root-y)}")
    grip.bind("<ButtonPress-1>",resize_down);grip.bind("<B1-Motion>",resize_move)
    def down(event):drag[:]=[event.x_root-root.winfo_x(),event.y_root-root.winfo_y()]
    def move(event):
        if floating:
            x=max(0,min(root.winfo_screenwidth()-100,event.x_root-drag[0]))
            y=max(0,min(root.winfo_screenheight()-60,event.y_root-drag[1]))
            root.geometry(f"+{x}+{y}")
    for widget in (mini,mini_title,mini_head,mini_note):
        widget.bind("<ButtonPress-1>",down);widget.bind("<B1-Motion>",move);widget.bind("<Double-Button-1>",lambda e:expand())
    icon_button(mini_head,"tray","收起至系统托盘",hide).pack(side="right",padx=2)
    icon_button(mini_head,"restore","恢复完整窗口",expand).pack(side="right",padx=2)
    float_button=icon_button(window_controls,"floating","悬浮窗口",float_mode,True);float_button.pack(side="left",padx=2)
    max_button=icon_button(window_controls,"max","最大化 / 还原",maximize);max_button.pack(side="left",padx=2)
    tray_button=icon_button(window_controls,"tray","收起至系统托盘" if tray_ok else "最小化",hide);tray_button.pack(side="left",padx=2)
    root.bind("<Escape>",lambda e:expand() if floating else None)
    rows={}; sessions={}; sid_order=[];selected_session=None;selected_round=None;q=queue.Queue(maxsize=1);stop=threading.Event()
    def resize(event=None):
        if event and event.widget is not main:return
        w=max(380,main.winfo_width()-45);session_name.configure(wraplength=w);prompt_label.configure(wraplength=w)
    main.bind("<Configure>",resize)
    def compact_toggle():
        if compact.get():
            side.pack_forget();history.pack_forget();root.geometry("790x620")
        else:
            side.pack(side="left",fill="y",padx=(0,12),before=main);history.pack(fill="both",expand=True)
            root.geometry(f"{max(900,width)}x{max(620,height)}")
    check(header,"紧凑视图",compact,compact_toggle).pack(side="right",padx=6)
    def update_distribution():
        r=rows.get(selected_round)
        if not r:return
        data=r["combined_distribution"] if include_agents.get() else r["own_distribution"]
        req=sum(x["requests"] for x in data);tokens=sum(x["tokens"] for x in data)
        dist_caption.configure(text=f"{req} 次已记录请求 · {fmt(tokens)} Token · {len(data)} 种配置" + ("（含可关联子代理）" if include_agents.get() else "（仅当前轮次）"))
        desired=[]
        for d in data:
            rp=f"{d['requests']:,} / {d['requests']/req:.1%}" if req else "—"
            tp=f"{d['tokens']:,} / {d['tokens']/tokens:.1%}" if tokens else "—"
            name=d["model"]+("（配置）" if d["inferred"] and d["model"]!="未记录" else "")
            desired.append((name,d["effort"],d["speed"],rp,tp,f"{d['direct']} / {d['child']}"))
        current=[tuple(map(str,dist_table.item(k,"values"))) for k in dist_table.get_children()]
        if current!=[tuple(map(str,v)) for v in desired]:
            first=dist_table.yview()[0]
            for key in dist_table.get_children():dist_table.delete(key)
            for v in desired:dist_table.insert("","end",values=v)
            dist_table.yview_moveto(first)

    def update_detail():
        r=rows.get(selected_round)
        if not r:return
        session_name.configure(text=r["title"])
        session_meta.configure(text=f"会话 ID …{r['session'][-8:]}    |    项目 {r['project'] or '—'}    |    第 {r['number']} 轮    |    {local(r['start'])}    |    {r['status']}")
        config_label.configure(text=f"模型与推理配置：{r['config']}"+(f"  ·  关联子代理轮次 {r['linked_agents']}" if r["linked_agents"] else ""))
        prompt_label.configure(text=f"第 {r['number']} 轮 · {r['prompt'] or '（没有用户消息记录）'}")
        mini_title.configure(text=f"●  {r['title'][:20]}  ·  #{r['number']}")
        inclusive=include_agents.get()
        own=r["usage"];cum=r["cumulative"]
        scoped=r["scoped_usage"] if inclusive else own
        scoped_cum=r["scoped_cumulative"] if inclusive else cum
        scope_title="含可关联子代理" if inclusive else "当前会话"
        metric_titles[0].configure(text=f"本轮 Token 用量（{scope_title}）")
        metric_titles[1].configure(text=f"会话累计 Token 用量（{scope_title}）")
        stat_titles[0].configure(text=f"本轮执行统计（{scope_title}）")
        stat_titles[1].configure(text=f"会话执行统计（{scope_title}）")
        for l,u in zip(mini_values,(scoped,scoped_cum)):
            l.configure(text=f"{shortnum(total(u))} tok  ·  {cache(u)}")
        mini_speed=(r["scoped_turn_stats"] if inclusive else r["turn_stats"])["tps"]
        mini_note.configure(text=f"{r['status']}  ·  输出速率 "+("—" if mini_speed is None else f"{mini_speed:.1f} tok/s（估算）")+"  ·  双击标题恢复")
        for i,u in enumerate((scoped,scoped_cum)):
            h,vals,foot=metrics[i]
            h.configure(text=f"{fmt(total(u))} tok")
            data=["—"]*6
            if u is not None:
                miss=u[0]-u[1]-u[4] if u[1]+u[4]<=u[0] else None
                data=[cache(u),fmt(miss),fmt(u[1]),fmt(u[4]),fmt(u[2]),fmt(u[3])]
            for l,v in zip(vals,data):l.configure(text=v)
            if inclusive and i==0 and scoped is not None:
                d=total(own) or 0
                foot.configure(text=f"当前会话 {fmt(d)} + 关联子代理 {fmt(total(scoped)-d)}")
            else:foot.configure(text=(r["source"] if i==0 else r["scoped_cumulative_note"] if inclusive else r["cumulative_note"]))
        for (count,values),stat in zip(stat_labels,((r["scoped_turn_stats"],r["scoped_session_stats"]) if inclusive else (r["turn_stats"],r["session_stats"]))):
            speed="—" if stat["tps"] is None else f"{stat['tps']:.1f} tok/s"
            turn_display=f"{stat.get('main_turns',stat['turns'])} 轮"
            if stat.get("child_turns"):turn_display+=f" + {stat['child_turns']} 子代理轮次"
            count.configure(text=f"{turn_display} · {stat['requests']} 次请求")
            for widget,value in zip(values,(duration_text(stat["model_s"] or None),duration_text(stat["tool_s"] or None),duration_text(stat["ttft"]),speed)):
                widget.configure(text=value)
        update_distribution()
    def change_scope():
        render_table(relocate=False)
    scope_switch.configure(command=change_scope)
    def render_table(relocate=False):
        nonlocal selected_round
        data=sessions.get(selected_session,[])
        keys={r["id"] for r in data}
        old_order=list(table.get_children())
        top_fraction=table.yview()[0]
        top_index=min(len(old_order)-1,max(0,round(top_fraction*len(old_order)))) if old_order else 0
        anchor=old_order[top_index] if old_order else None
        wanted=[r["id"] for r in data]
        structural=old_order!=wanted
        for k in old_order:
            if k not in keys:table.delete(k)
        for i,r in enumerate(data):
            u=r["scoped_usage"] if include_agents.get() else r["usage"]
            preview=r["prompt"] or "（无用户消息）"
            v=(local(r["start"]),f"#{r['number']}",preview,r["config"],r["status"],fmt(total(u)),cache(u))
            if table.exists(r["id"]):
                if tuple(map(str,table.item(r["id"],"values")))!=tuple(map(str,v)):table.item(r["id"],values=v)
                if structural and table.index(r["id"])!=i:table.move(r["id"],"",i)
            else:table.insert("",i,iid=r["id"],values=v)
        if data:
            if selected_round not in keys:selected_round=data[0]["id"];relocate=True
            if table.selection()!=(selected_round,):table.selection_set(selected_round)
            if relocate:table.see(selected_round)
            elif structural and anchor in keys:
                table.yview_moveto(wanted.index(anchor)/max(1,len(wanted)))
            update_detail()
    def scroll_history(*args):
        follow.set(False)
        table.yview(*args)
    scroll.configure(command=scroll_history)
    def manual_scroll(event=None):
        follow.set(False)
    for seq in ("<MouseWheel>","<Button-4>","<Button-5>","<Prior>","<Next>","<Home>","<End>"):
        table.bind(seq,manual_scroll,add="+")
    def choose_session(event=None):
        nonlocal selected_session,selected_round
        selection=sl.curselection()
        if not selection or selection[0]>=len(sid_order):return
        sid=sid_order[selection[0]]
        if sid!=selected_session:
            follow.set(False);selected_session=sid;selected_round=None;render_table(relocate=True)
    sl.bind("<<ListboxSelect>>",choose_session)
    def choose_round(event=None):
        nonlocal selected_round
        selection=table.selection()
        if selection and selection[0]!=selected_round:
            follow.set(False);selected_round=selection[0];update_detail()
    table.bind("<<TreeviewSelect>>",choose_round)
    def worker():
        m=Monitor(home)
        while not stop.is_set():
            try:result=m.refresh();item=(result,None)
            except Exception as e:item=(None,type(e).__name__)
            try:q.put_nowait(item)
            except queue.Full:
                try:q.get_nowait()
                except queue.Empty:pass
                try:q.put_nowait(item)
                except queue.Full:pass
            stop.wait(2)
    def poll():
        nonlocal rows,sessions,sid_order,selected_session,selected_round
        try:result,err=q.get_nowait()
        except queue.Empty:root.after(300,poll);return
        if err:status.configure(text="日志读取异常："+err+"，稍后重试。")
        else:
            data,n,errs=result;rows={r["id"]:r for r in data};sessions={}
            for r in data:sessions.setdefault(r["session"],[]).append(r)
            ordered=sorted(sessions,key=lambda s:max(r["last"] for r in sessions[s]),reverse=True)
            if ordered!=sid_order:
                sl.delete(0,"end");sid_order=ordered
                for sid in sid_order:
                    r=sessions[sid][0];t=r["title"]
                    sl.insert("end",("● " if any(x["status"]=="执行中" for x in sessions[sid]) else "   ")+t)
            if data:
                previous=(selected_session,selected_round)
                if follow.get():
                    r=max(data,key=lambda r:r["last"]);selected_session=r["session"];selected_round=r["id"]
                elif selected_session not in sessions:
                    selected_session=ordered[0];selected_round=None
                idx=sid_order.index(selected_session)
                if sl.curselection()!=(idx,):
                    sl.selection_clear(0,"end");sl.selection_set(idx)
                    if previous[0]!=selected_session:sl.see(idx)
                render_table(relocate=(selected_session,selected_round)!=previous)
            status.configure(text=f"● 已更新 {dt.datetime.now():%H:%M:%S}  ·  {len(sessions)} 会话 / {n} 日志"+(f" · {errs} 条异常" if errs else ""))
        root.after(300,poll)
    def close():
        stop.set();tray.stop();root.destroy()
    def tray_pump():
        if stop.is_set():return
        try:
            while True:
                cmd=tray_commands.get_nowait()
                if cmd=="exit":close();return
                if cmd=="show":reveal("full")
                if cmd=="float":reveal("float")
        except queue.Empty:pass
        root.after(100,tray_pump)
    root.protocol("WM_DELETE_WINDOW",hide if tray_ok else close)
    root.bind("<Alt-F4>",lambda e:(hide() if tray_ok else close(),"break")[1])
    root.after(100,tray_pump);root.deiconify()
    threading.Thread(target=worker,daemon=True).start();root.after(100,poll)
    smoke_ok=False
    if smoke:
        def verify_ui():
            nonlocal smoke_ok,selected_session,selected_round
            try:
                assert rows and sid_order and selected_session and selected_round
                assert table.selection() and session_name.cget("text")==rows[selected_round]["title"]
                assert "第" in prompt_label.cget("text") and rows[selected_round]["number"]>0
                assert rows[selected_round]["config"] in config_label.cget("text")
                assert any(r["prompt"] for r in rows.values())
                assert metrics[0][0].cget("text").endswith("tok")
                show_distribution();root.update_idletasks()
                assert dist_view.winfo_ismapped() and len(dist_table.get_children())==len(rows[selected_round]["combined_distribution"])
                include_agents.set(False);change_scope()
                assert len(dist_table.get_children())==len(rows[selected_round]["own_distribution"])
                show_history();include_agents.set(True);change_scope()
                example=next((r for r in rows.values() if r["linked_agents"] and total(r["scoped_usage"])>total(r["usage"] or ZERO)),None)
                if example:
                    selected_session=example["session"];selected_round=example["id"];follow.set(False)
                    include_agents.set(True);change_scope()
                    assert metrics[0][0].cget("text")==f"{fmt(total(example['scoped_usage']))} tok"
                    assert metrics[1][0].cget("text")==f"{fmt(total(example['scoped_cumulative']))} tok"
                    include_agents.set(False);change_scope()
                    assert metrics[0][0].cget("text")==f"{fmt(total(example['usage']))} tok"
                    assert metrics[1][0].cget("text")==f"{fmt(total(example['cumulative']))} tok"
                    include_agents.set(True);change_scope()
                root.update_idletasks()
                assert footer.winfo_ismapped() and history.winfo_ismapped() and table.winfo_height()>80
                root.update_idletasks()
                for _,values in stat_labels:
                    assert all(w.winfo_ismapped() for w in values)
                    assert values[0].winfo_x()==values[2].winfo_x() and values[1].winfo_x()==values[3].winfo_x()
                    assert values[0].winfo_y()==values[1].winfo_y() and values[2].winfo_y()==values[3].winfo_y()
                if len(sid_order)>1:
                    initial=selected_session;i=next(i for i,s in enumerate(sid_order) if s!=initial)
                    sl.selection_clear(0,"end");sl.selection_set(i);choose_session()
                    assert selected_session!=initial and rows[selected_round]["session"]==selected_session
                show_history()
                largest=max(sessions,key=lambda key:len(sessions[key]))
                idx=sid_order.index(largest);sl.selection_clear(0,"end");sl.selection_set(idx);choose_session()
                root.update_idletasks()
                table.yview_moveto(.5);root.update_idletasks()
                before=table.yview()[0]
                assert before>.1,(before,len(table.get_children()))
                manual_scroll();assert not follow.get()
                render_table(relocate=False);root.update_idletasks()
                assert abs(before-table.yview()[0])<.00001,(before,table.yview())
                compact.set(True);compact_toggle();compact.set(False);compact_toggle()
                float_mode();root.update_idletasks();assert floating and mini.winfo_ismapped() and mini_values[0].cget("text").find("tok")>=0
                expand();root.update_idletasks();assert not floating and body.winfo_ismapped()
                assert tray.registered, tray.error
                assert header.cget("cursor")=="arrow" and brand.cget("cursor")=="arrow"
                assert all(b.cget("image") for b in (float_button,max_button,tray_button))
                maximize();root.update_idletasks();assert maximized and str(max_button.cget("image"))==str(icons["restore"])
                maximize();root.update_idletasks();assert not maximized and str(max_button.cget("image"))==str(icons["max"])
                # Exercise movement through the same handlers, then restore original position.
                from types import SimpleNamespace
                root.update_idletasks();orig=(root.winfo_x(),root.winfo_y())
                full_down(SimpleNamespace(x_root=orig[0]+10,y_root=orig[1]+10))
                full_move(SimpleNamespace(x_root=orig[0]+40,y_root=orig[1]+30));root.update_idletasks()
                assert (root.winfo_x(),root.winfo_y())!=(orig[0],orig[1])
                root.geometry(f"+{orig[0]}+{orig[1]}")
                hide()
                def check_hidden():
                    try:
                        assert root.state()=="withdrawn",root.state()
                        assert tray.registered
                        assert tray.test_callback(nt.CALLBACK,1,nt.WM_LBUTTONUP)
                        root.after(400,finish)
                    except Exception:close();raise
                def finish():
                    nonlocal smoke_ok
                    try:
                        assert root.state()=="normal" and bool(root.overrideredirect())
                        smoke_ok=True
                        print("PASS: UI, scope, scroll, draggable borderless window, registered tray, hide/click restore, exit event")
                        assert tray.test_callback(nt.EXIT)
                    except Exception:close();raise
                root.after(300,check_hidden)
            except Exception:
                close();raise
        root.after(12000,verify_ui)
    root.mainloop()
    if smoke and (not smoke_ok or tray.thread.is_alive()):raise SystemExit(1)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--self-test",action="store_true")
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--smoke",action="store_true")
    parser.add_argument("--quit",action="store_true")
    parser.add_argument("--home",type=pathlib.Path,default=HOME)
    args=parser.parse_args()
    if args.self_test:self_test()
    elif args.check:
        rows,n,errors=Monitor(args.home).refresh()
        print("files",n,"turns",len(rows),"errors",errors)
        for r in rows[:5]:
            print("turn:",r["start"],r["status"],r["source"],"usage",r["usage"],"cache",cache(r["usage"]),"cumulative",r["cumulative"],"stats",r["turn_stats"])
        assert rows and any(r["usage"] for r in rows)
    elif args.quit:
        import native_tray as nt
        raise SystemExit(0 if nt.signal_existing(nt.EXIT,1) else 1)
    else:
        import native_tray as nt
        mutex=nt.claim() if not args.smoke else None
        if args.smoke or mutex:
            try:gui(args.home,args.smoke)
            finally:
                if mutex:nt.CloseHandle(mutex)

