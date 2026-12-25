# SPDX-License-Identifier: MIT
# Copyright (c) 2026 445461407 (https://github.com/445461407/codex-token-monitor)
"""Native Windows notification-area icon. No third-party runtime dependency."""
from __future__ import annotations
import ctypes as C, os, queue, threading, time
from ctypes import wintypes as W
from pathlib import Path

USER=C.WinDLL("user32",use_last_error=True)
KERNEL=C.WinDLL("kernel32",use_last_error=True)
SHELL=C.WinDLL("shell32",use_last_error=True)
LRESULT=C.c_ssize_t
WNDPROC=C.WINFUNCTYPE(LRESULT,W.HWND,W.UINT,W.WPARAM,W.LPARAM)
WM_DESTROY=2; WM_CLOSE=0x10; WM_NULL=0
WM_APP=0x8000; CALLBACK=WM_APP+1; SHOW=WM_APP+2; EXIT=WM_APP+3
WM_LBUTTONUP=0x0202; WM_LBUTTONDBLCLK=0x0203; WM_RBUTTONUP=0x0205; WM_CONTEXTMENU=0x007B
BASE_CLASS="CodexTokenMonitor.NativeTray.v1"
WINDOW_TITLE="CodexTokenMonitorTray"
MUTEX="Local\\CodexTokenMonitor.NativeTray.v1"

class WNDCLASSW(C.Structure):
    _fields_=[("style",W.UINT),("lpfnWndProc",WNDPROC),("cbClsExtra",C.c_int),("cbWndExtra",C.c_int),
              ("hInstance",W.HINSTANCE),("hIcon",W.HANDLE),("hCursor",W.HANDLE),("hbrBackground",W.HANDLE),
              ("lpszMenuName",W.LPCWSTR),("lpszClassName",W.LPCWSTR)]
class GUID(C.Structure):
    _fields_=[("Data1",W.DWORD),("Data2",W.WORD),("Data3",W.WORD),("Data4",C.c_ubyte*8)]
class NOTIFYICONDATAW(C.Structure):
    _fields_=[("cbSize",W.DWORD),("hWnd",W.HWND),("uID",W.UINT),("uFlags",W.UINT),("uCallbackMessage",W.UINT),
              ("hIcon",W.HANDLE),("szTip",W.WCHAR*128),("dwState",W.DWORD),("dwStateMask",W.DWORD),
              ("szInfo",W.WCHAR*256),("uVersion",W.UINT),("szInfoTitle",W.WCHAR*64),("dwInfoFlags",W.DWORD),
              ("guidItem",GUID),("hBalloonIcon",W.HANDLE)]
def proto(dll,name,restype,args):
    f=getattr(dll,name);f.restype=restype;f.argtypes=args;return f
RegisterClass=proto(USER,"RegisterClassW",W.ATOM,[C.POINTER(WNDCLASSW)])
CreateWindow=proto(USER,"CreateWindowExW",W.HWND,[W.DWORD,W.LPCWSTR,W.LPCWSTR,W.DWORD,C.c_int,C.c_int,C.c_int,C.c_int,W.HWND,W.HMENU,W.HINSTANCE,C.c_void_p])
DefWindowProc=proto(USER,"DefWindowProcW",LRESULT,[W.HWND,W.UINT,W.WPARAM,W.LPARAM])
DestroyWindow=proto(USER,"DestroyWindow",W.BOOL,[W.HWND])
UnregisterClass=proto(USER,"UnregisterClassW",W.BOOL,[W.LPCWSTR,W.HINSTANCE])
PostMessage=proto(USER,"PostMessageW",W.BOOL,[W.HWND,W.UINT,W.WPARAM,W.LPARAM])
PostQuit=proto(USER,"PostQuitMessage",None,[C.c_int])
GetMessage=proto(USER,"GetMessageW",C.c_int,[C.POINTER(W.MSG),W.HWND,W.UINT,W.UINT])
Translate=proto(USER,"TranslateMessage",W.BOOL,[C.POINTER(W.MSG)])
Dispatch=proto(USER,"DispatchMessageW",LRESULT,[C.POINTER(W.MSG)])
RegisterMessage=proto(USER,"RegisterWindowMessageW",W.UINT,[W.LPCWSTR])
CreatePopupMenu=proto(USER,"CreatePopupMenu",W.HMENU,[])
AppendMenu=proto(USER,"AppendMenuW",W.BOOL,[W.HMENU,W.UINT,C.c_size_t,W.LPCWSTR])
TrackPopup=proto(USER,"TrackPopupMenu",W.BOOL,[W.HMENU,W.UINT,C.c_int,C.c_int,C.c_int,W.HWND,C.c_void_p])
DestroyMenu=proto(USER,"DestroyMenu",W.BOOL,[W.HMENU])
GetCursorPos=proto(USER,"GetCursorPos",W.BOOL,[C.POINTER(W.POINT)])
Foreground=proto(USER,"SetForegroundWindow",W.BOOL,[W.HWND])
LoadImage=proto(USER,"LoadImageW",W.HANDLE,[W.HINSTANCE,W.LPCWSTR,W.UINT,C.c_int,C.c_int,W.UINT])
LoadIcon=proto(USER,"LoadIconW",W.HANDLE,[W.HINSTANCE,C.c_void_p])
DestroyIcon=proto(USER,"DestroyIcon",W.BOOL,[W.HANDLE])
FindWindow=proto(USER,"FindWindowW",W.HWND,[W.LPCWSTR,W.LPCWSTR])
Notify=proto(SHELL,"Shell_NotifyIconW",W.BOOL,[W.DWORD,C.POINTER(NOTIFYICONDATAW)])
GetModule=proto(KERNEL,"GetModuleHandleW",W.HMODULE,[W.LPCWSTR])
CreateMutex=proto(KERNEL,"CreateMutexW",W.HANDLE,[C.c_void_p,W.BOOL,W.LPCWSTR])
CloseHandle=proto(KERNEL,"CloseHandle",W.BOOL,[W.HANDLE])
SystemParameters=proto(USER,"SystemParametersInfoW",W.BOOL,[W.UINT,W.UINT,C.c_void_p,W.UINT])

def work_area():
    r=W.RECT()
    if SystemParameters(0x0030,0,C.byref(r),0):return (r.left,r.top,r.right-r.left,r.bottom-r.top)
    return None

def signal_existing(msg=SHOW,wait=2):
    end=time.monotonic()+wait
    while time.monotonic()<end:
        hwnd=FindWindow(BASE_CLASS,WINDOW_TITLE)
        if hwnd:return bool(PostMessage(hwnd,msg,0,0))
        time.sleep(.05)
    return False

def claim():
    C.set_last_error(0)
    h=CreateMutex(None,False,MUTEX);err=C.get_last_error()
    if not h:raise OSError(err,"CreateMutex failed")
    if err==183:
        CloseHandle(h);signal_existing();return None
    return h

class NativeTray:
    def __init__(self,commands,icon_path,smoke=False):
        self.commands=commands;self.icon_path=str(icon_path);self.ready=threading.Event()
        self.registered=False;self.hwnd=None;self.icon=None;self.own_icon=False;self.error=None
        self.classname=BASE_CLASS+(".test."+str(os.getpid()) if smoke else "")
        self.thread=threading.Thread(target=self.run,name="native-tray",daemon=True)
        self.thread.start()
    def add_icon(self):
        nid=self.nid
        self.registered=bool(Notify(0,C.byref(nid)))
        return self.registered
    def popup(self,hwnd):
        menu=CreatePopupMenu()
        if not menu:return
        try:
            AppendMenu(menu,0,101,"打开监控窗口")
            AppendMenu(menu,0,102,"悬浮窗口")
            AppendMenu(menu,0x0800,0,None)
            AppendMenu(menu,0,103,"退出")
            pt=W.POINT();GetCursorPos(C.byref(pt));Foreground(hwnd)
            command=TrackPopup(menu,0x0100|0x0002,pt.x,pt.y,0,hwnd,None)
            PostMessage(hwnd,WM_NULL,0,0)
            if command in (101,102,103):self.commands.put({101:"show",102:"float",103:"exit"}[command])
        finally:DestroyMenu(menu)
    def run(self):
        hinst=GetModule(None);taskbar_changed=RegisterMessage("TaskbarCreated")
        @WNDPROC
        def proc(hwnd,msg,wparam,lparam):
            try:
                if msg==CALLBACK:
                    event=int(lparam)&0xffff
                    if event in (WM_LBUTTONUP,WM_LBUTTONDBLCLK):self.commands.put("show")
                    elif event in (WM_RBUTTONUP,WM_CONTEXTMENU):self.popup(hwnd)
                    return 0
                if msg==SHOW:self.commands.put("show");return 0
                if msg==EXIT:self.commands.put("exit");return 0
                if msg==taskbar_changed and hasattr(self,"nid"):self.add_icon();return 0
                if msg==WM_CLOSE:DestroyWindow(hwnd);return 0
                if msg==WM_DESTROY:
                    if hasattr(self,"nid"):Notify(2,C.byref(self.nid))
                    self.registered=False;PostQuit(0);return 0
            except Exception as e:self.error=type(e).__name__
            return DefWindowProc(hwnd,msg,wparam,lparam)
        self._proc=proc
        registered_class=False
        try:
            wc=WNDCLASSW();wc.lpfnWndProc=proc;wc.hInstance=hinst;wc.lpszClassName=self.classname
            if not RegisterClass(C.byref(wc)):raise C.WinError(C.get_last_error())
            registered_class=True
            hwnd=CreateWindow(0,self.classname,WINDOW_TITLE,0,0,0,0,0,None,None,hinst,None)
            if not hwnd:raise C.WinError(C.get_last_error())
            self.hwnd=hwnd
            self.icon=LoadImage(None,self.icon_path,1,0,0,0x0010|0x0040)
            self.own_icon=bool(self.icon)
            if not self.icon:self.icon=LoadIcon(None,C.c_void_p(32512))
            nid=NOTIFYICONDATAW();nid.cbSize=C.sizeof(nid);nid.hWnd=hwnd;nid.uID=1;nid.uFlags=1|2|4
            nid.uCallbackMessage=CALLBACK;nid.hIcon=self.icon;nid.szTip="Codex Token 监控"
            self.nid=nid;self.add_icon();self.ready.set()
            msg=W.MSG()
            while True:
                result=GetMessage(C.byref(msg),None,0,0)
                if result<=0:break
                Translate(C.byref(msg));Dispatch(C.byref(msg))
        except Exception as e:self.error=f"{type(e).__name__}: {e}"
        finally:
            if self.registered and hasattr(self,"nid"):Notify(2,C.byref(self.nid))
            self.registered=False
            if self.hwnd:DestroyWindow(self.hwnd);self.hwnd=None
            if self.own_icon and self.icon:DestroyIcon(self.icon)
            if registered_class:UnregisterClass(self.classname,hinst)
            self.ready.set()
    def stop(self):
        if self.hwnd:PostMessage(self.hwnd,WM_CLOSE,0,0)
        self.thread.join(2)
    def test_callback(self,msg,w=0,l=0):
        return bool(self.hwnd and PostMessage(self.hwnd,msg,w,l))

