"""UI responsiveness and latency regressions. Portable: no DPAPI, GPU or hooks."""
import json
import queue
import sqlite3
import types

import pytest

from lightningflow.desktop import state


@pytest.fixture
def plain_storage(monkeypatch):
    # The DPAPI envelope is Windows-only and covered by test_protected_storage.
    monkeypatch.setattr(state.storage,'dumps',json.dumps)
    monkeypatch.setattr(state.storage,'loads',json.loads)
    monkeypatch.setattr(state.storage,'protected',lambda text:True)


def stored(path):
    with sqlite3.connect(path) as connection:
        return {row[0]:json.loads(row[1]) for row in connection.execute('SELECT id,payload FROM transcripts ORDER BY rowid')}


def test_deferred_history_is_visible_immediately_and_persisted_on_flush(tmp_path,plain_storage):
    path=tmp_path/'history.sqlite3'
    history=state.History(path,True)
    row=history.add({'id':'a','text':'first'},defer=True)
    assert history.rows[0] is row and stored(path)=={}
    history.flush()
    assert stored(path)['a']['text']=='first'
    assert history.pending=={}


def test_synchronous_add_supersedes_pending_write(tmp_path,plain_storage):
    path=tmp_path/'history.sqlite3'
    history=state.History(path,True)
    history.add({'id':'a','text':'stale'},defer=True)
    history.add({'id':'a','text':'fresh'})
    history.flush()
    assert stored(path)['a']['text']=='fresh'


def test_deferred_rows_keep_insertion_order_and_latest_version(tmp_path,plain_storage):
    path=tmp_path/'history.sqlite3'
    history=state.History(path,True)
    history.add({'id':'a','text':'one'},defer=True)
    history.add({'id':'b','text':'two'},defer=True)
    history.add({'id':'a','text':'one, final'},defer=True)
    history.flush()
    rows=stored(path)
    assert list(rows)==['b','a'] and rows['a']['text']=='one, final'
    assert [row['id'] for row in state.History(path,True).rows][:2]==[row['id'] for row in history.rows][:2]


def test_close_flushes_and_clear_or_disable_drops_pending(tmp_path,plain_storage):
    path=tmp_path/'history.sqlite3'
    history=state.History(path,True)
    history.add({'id':'kept','text':'kept'},defer=True)
    history.close()
    assert 'kept' in stored(path)
    history=state.History(path,True)
    history.add({'id':'gone','text':'gone'},defer=True)
    history.clear(); history.flush()
    assert stored(path)=={}
    history.add({'id':'off','text':'off'},defer=True)
    history.configure(False); history.flush()
    assert stored(path)=={}


def test_deferred_history_without_storage_stays_in_memory(tmp_path,plain_storage):
    history=state.History(tmp_path/'history.sqlite3',False)
    history.add({'id':'a','text':'session only'},defer=True)
    history.flush()
    assert history.pending=={} and history.rows[0]['text']=='session only'
    assert not (tmp_path/'history.sqlite3').exists()


def desktop_app_class():
    import importlib,sys
    if sys.platform=='win32':
        return importlib.import_module('lightningflow.desktop.app').DesktopApp
    # Off Windows, stub only the native shell helpers to test the pure event loop.
    stub=types.ModuleType('lightningflow.desktop.windows')
    stub.Tray=stub.SingleInstance=object
    stub.dark_titlebar=lambda *args:None;stub.startup_enabled=lambda:False
    saved={name:sys.modules.get(name) for name in ('lightningflow.desktop.windows','lightningflow.desktop.app')}
    sys.modules['lightningflow.desktop.windows']=stub;sys.modules.pop('lightningflow.desktop.app',None)
    try: return importlib.import_module('lightningflow.desktop.app').DesktopApp
    finally:
        for name,module in saved.items():
            if module is None: sys.modules.pop(name,None)
            else: sys.modules[name]=module


def run_poll(events):
    DesktopApp=desktop_app_class()
    handled=[]
    fake=types.SimpleNamespace(closing=False,tray=None,engine=None,events=queue.Queue(),
        COALESCED=DesktopApp.COALESCED,handle_event=lambda event:handled.append(event))
    for event in events: fake.events.put(event)
    DesktopApp.poll_events(fake,reschedule=False)
    return handled


def test_poll_coalesces_only_consecutive_superseded_events():
    pytest.importorskip('customtkinter')
    handled=run_poll([{'event':'level','level':.1},{'event':'level','level':.2},{'event':'partial','text':'a'},
        {'event':'partial','text':'ab'},{'event':'status','state':'processing'},{'event':'level','level':.3},
        {'event':'result','id':'x'},{'event':'partial','text':''}])
    assert handled==[{'event':'level','level':.2},{'event':'partial','text':'ab'},{'event':'status','state':'processing'},
        {'event':'level','level':.3},{'event':'result','id':'x'},{'event':'partial','text':''}]


def test_poll_never_drops_or_reorders_non_coalesced_events():
    pytest.importorskip('customtkinter')
    events=[{'event':'status','state':'starting'},{'event':'notice','message':'1'},{'event':'result','id':'r'},
            {'event':'status','state':'ready'}]
    assert run_poll(events)==events


class Recorder:
    def __init__(self): self.calls=[]
    def configure(self,**options): self.calls.append(options)


def test_reconfigure_skips_identical_values():
    pytest.importorskip('customtkinter')
    from lightningflow.desktop.widgets import reconfigure
    widget=Recorder()
    assert reconfigure(widget,text='Ready',text_color=('#1','#2'))
    assert not reconfigure(widget,text='Ready',text_color=('#1','#2'))
    assert reconfigure(widget,text='Recording',text_color=('#1','#2'))
    assert widget.calls==[{'text':'Ready','text_color':('#1','#2')},{'text':'Recording'}]


@pytest.fixture
def root():
    tk=pytest.importorskip('tkinter')
    pytest.importorskip('customtkinter')
    try: window=tk.Tk()
    except tk.TclError: pytest.skip('No display for Tk')
    window.withdraw()
    yield window
    window.destroy()


def test_fonts_are_shared_per_interpreter(root):
    from lightningflow.desktop import widgets
    first=widgets.font(14,True)
    assert widgets.font(14,True) is first and widgets.font(14) is not first


def test_waveform_coalesces_level_draws_and_recolors_once(root,monkeypatch):
    from lightningflow.desktop import widgets
    monkeypatch.setattr(widgets,'animations_enabled',lambda:True)
    wave=widgets.Waveform(root,width=200,height=40)
    wave.winfo_viewable=lambda:1  # The test root is withdrawn.
    draws=[]
    original=wave.draw
    wave.draw=lambda:(draws.append(1),original())[1]
    recolors=[]
    item_configure=wave.itemconfigure
    wave.itemconfigure=lambda *args,**options:(recolors.append(options),item_configure(*args,**options))[1]
    for level in (.2,.4,.6,.8):wave.set(level,True)
    assert len(draws)==1 and wave.job is not None
    assert len(recolors)==len(wave.items)
    wave._frame()
    assert len(draws)==2 and len(recolors)==len(wave.items)
    # Becoming inactive with no animation pending must flatten immediately.
    wave.after_cancel(wave.job); wave.job=None
    wave.set(0,False)
    assert len(draws)==3 and wave.level==0


def test_non_speech_tokens_are_reused_and_identical():
    tokenizers=pytest.importorskip('tokenizers')
    from tokenizers import models,pre_tokenizers
    from lightningflow._vendor.faster_whisper.tokenizer import Tokenizer,_NON_SPEECH
    vocab={symbol:index for index,symbol in enumerate(['[UNK]',' -',' \'','"','#','(',')','*','♪',' ♪','<<','>>'])}
    backend=tokenizers.Tokenizer(models.WordLevel(vocab,unk_token='[UNK]'))
    backend.pre_tokenizer=pre_tokenizers.Whitespace()
    _NON_SPEECH.clear()
    first=Tokenizer(backend,False).non_speech_tokens
    assert Tokenizer(backend,False)._non_speech_tokens()==first
    assert Tokenizer(backend,False).non_speech_tokens is first
    other=tokenizers.Tokenizer(models.WordLevel({'[UNK]':0,' -':1,' \'':2},unk_token='[UNK]'))
    assert Tokenizer(other,False).non_speech_tokens is not first
