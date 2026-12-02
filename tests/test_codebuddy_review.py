"""Independent bounded-process/privacy checks; no real CLI, account, or data."""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
from unittest.mock import patch

from ai_providers import codebuddy as cb


def test_combined_stdout_stderr_limit_is_enforced(tmp_path):
    command=[sys.executable,'-c','import sys;sys.stdout.write("o"*50000);sys.stdout.flush();sys.stderr.write("e"*50000);sys.stderr.flush()']
    code,out,err,failure=cb.bounded_process(command,'',{'PATH':'/usr/bin:/bin'},str(tmp_path),3,limit=70000)
    assert failure=='output_limit'
    # A single nonblocking read may cross the limit by at most one read chunk.
    assert 70000<len(out.encode())+len(err.encode())<=70000+65536


def test_blocked_stdin_has_total_deadline_and_kills_descendant(tmp_path):
    marker=tmp_path/'fictional-child.pid'
    program='import subprocess,sys,time;from pathlib import Path;p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]);Path(sys.argv[1]).write_text(str(p.pid));time.sleep(30)'
    start=monotonic()
    _,_,_,failure=cb.bounded_process([sys.executable,'-c',program,str(marker)],'x'*3000000,{'PATH':'/usr/bin:/bin'},str(tmp_path),.5)
    assert failure=='timeout' and monotonic()-start<2
    assert marker.exists()
    state=subprocess.run(['ps','-o','stat=','-p',marker.read_text()],capture_output=True,text=True,timeout=1).stdout.strip()
    assert not state or state.startswith('Z')


def test_profile_guard_never_opens_auth_or_state_payloads(tmp_path):
    profile=tmp_path/'data'/'ai'/'codebuddy-profile';profile.mkdir(parents=True)
    credentials=[profile/'credentials.json',profile/'.credentials.json',profile/'auth.json',profile/'user-state.json',profile/'auth'/'account.info']
    for path in credentials:path.parent.mkdir(exist_ok=True);path.write_text('fictional credential sentinel; never inspect')
    settings=profile/'settings.json';settings.write_text('{}')
    original=Path.open;opened=[]
    def controlled(self,*args,**kwargs):
        if str(self).startswith(str(profile)):
            assert self==settings,'credential/state file opened'
            opened.append(self)
        return original(self,*args,**kwargs)
    with patch.object(Path,'open',controlled):assert cb.inspect_profile({'codebuddy_profile':str(profile)})==profile
    assert opened==[settings]


def test_regular_success_text_with_login_word_does_not_count_as_auth_error():
    raw=json.dumps({'result':json.dumps({'hospital':'fictional /login clinic'})})
    assert cb.classify(0,raw,'','')==''
    assert cb.classify(0,raw,'Authentication required','')=='auth_required'
    assert cb.classify(3,'','403 Forbidden','')=='permission_error'


def test_log_cleanup_refuses_dot_codebuddy_parent_symlink(tmp_path):
    profile=tmp_path/'data'/'ai'/'codebuddy-profile';profile.mkdir(parents=True)
    outside=tmp_path/'outside';(outside/'logs').mkdir(parents=True)
    sentinel=outside/'logs'/'keep.txt';sentinel.write_text('fictional outside log')
    (profile/'.codebuddy').symlink_to(outside,target_is_directory=True)
    import pytest
    with pytest.raises(cb.UnsafeProfile):cb.cleanup_run_logs(profile)
    assert sentinel.read_text()=='fictional outside log'


def test_nested_auth_error_and_run_log_cleanup_preserve_auth(tmp_path):
    profile=tmp_path/'data'/'ai'/'codebuddy-profile';profile.mkdir(parents=True)
    config={'codebuddy_profile':str(profile),'codebuddy_site':'cn'}
    auth=profile/'Library/Application Support/CodeBuddyExtension/Data/Public/auth/account.info'
    auth.parent.mkdir(parents=True);auth.write_text('fictional auth sentinel')
    executable=tmp_path/'fictional-cli';executable.write_text('fictional');executable.chmod(0o700)
    def process(*args,**kwargs):
        logs=profile/'logs';logs.mkdir();(logs/'request.log').write_text('fictional source')
        return 0,json.dumps({'result':'Authentication required. Please use /login'}),'',''
    with patch.object(cb,'capabilities',return_value={'supported':True,'version':'fictional'}), \
         patch.object(cb,'sandbox_command',side_effect=lambda command,*args,**kwargs: (command,False)), \
         patch.object(cb,'bounded_process',side_effect=process):
        value,state,_=cb.run(str(executable),{'source':'fictional source'},{'type':'object'},'fictional instructions',2,config)
    assert value=={} and state=='auth_required'
    assert not (profile/'logs').exists() and auth.exists()
