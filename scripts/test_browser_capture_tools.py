"""只用本地虚构页面/图片；不访问外站、不登录任何账号。"""
import importlib.util
from io import BytesIO
import json
from contextlib import redirect_stdout
from io import StringIO
import sys
from pathlib import Path
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

HERE = Path(__file__).resolve().parent

def module(name):
    spec = importlib.util.spec_from_file_location(name, HERE/(name+'.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

record = module('record_browser_steps')
pick = module('pick_and_mask')

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {
            '/': '<body style="background:#ffcc11"><h1>虚构域名管理页面</h1></body>',
            '/login': '<body><label>登录</label><input type="password"></body>',
            '/iframe': '<body><iframe src="/child"></iframe></body>',
            '/child': '<body>API Token：仅虚构的秘密</body>',
            '/api%2Dtoken': '<body>结果页面</body>',
        }.get(self.path, '<body>演示</body>')
        raw = ('<!doctype html><meta charset="utf-8">'+body).encode()
        self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8')
        self.end_headers(); self.wfile.write(raw)
    def log_message(self,*args):
        pass

class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(channel='chrome',headless=True)
        cls.context = cls.browser.new_context(viewport={'width':640,'height':480})
        cls.context.route('**/*',lambda route: route.continue_() if route.request.url.startswith(cls.base+'/') else route.abort())
    @classmethod
    def tearDownClass(cls):
        cls.context.close(); cls.browser.close(); cls.playwright.stop()
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()
    def setUp(self):
        self.page = self.context.new_page()
    def tearDown(self):
        self.page.close()
    def capture(self,path='/',latched=False):
        self.page.goto(self.base+path)
        return record.safe_screenshot(self.page,latched,local_test=True)
    def assertSolid(self,png):
        with Image.open(BytesIO(png)) as im:
            self.assertEqual(im.getextrema(),((203,203),(213,213),(225,225)))
    def test_普通页面保留画面(self):
        png,masked,_ = self.capture()
        self.assertFalse(masked)
        with Image.open(BytesIO(png)) as im:
            self.assertGreater(len(im.getcolors(im.width*im.height)),1)
    def test_密码框整页遮挡(self):
        png,masked,_ = self.capture('/login');self.assertTrue(masked);self.assertSolid(png)
    def test_编码令牌地址整页遮挡(self):
        png,masked,_ = self.capture('/api%2Dtoken');self.assertTrue(masked);self.assertSolid(png)
    def test_框架令牌也遮挡(self):
        self.page.goto(self.base+'/iframe');self.page.frames[1].wait_for_load_state()
        png,masked,_ = record.safe_screenshot(self.page,local_test=True)
        self.assertTrue(masked);self.assertSolid(png)
    def test_动态出现及锁定后消失仍遮挡(self):
        self.page.goto(self.base+'/')
        self.page.evaluate("document.body.innerHTML='<h1>令牌：虚构值</h1>'")
        png,masked,_ = record.safe_screenshot(self.page,local_test=True)
        self.assertTrue(masked);self.assertSolid(png)
        self.page.evaluate("document.body.innerHTML='<h1>普通页面</h1>'")
        png,masked,_ = record.safe_screenshot(self.page,latched=masked,local_test=True)
        self.assertTrue(masked);self.assertSolid(png)
    def test_截图期间出现密钥写盘前被遮挡(self):
        self.page.goto(self.base+'/')
        original = self.page.screenshot
        def race(**kwargs):
            self.page.evaluate("document.body.innerHTML='<h1>API key 虚构值</h1>'")
            return original(**kwargs)
        self.page.screenshot = race
        png,masked,_ = record.safe_screenshot(self.page,local_test=True)
        self.assertTrue(masked);self.assertSolid(png)
    def test_非清单域名拒绝保留原图(self):
        self.assertFalse(record.trusted_url('https://cloudflare.com.evil.invalid/'))
        self.assertTrue(record.trusted_url('https://dash.cloudflare.com/'))
        png,masked,_ = self.capture();self.assertFalse(masked)
        png,masked,_ = record.safe_screenshot(self.page)
        self.assertTrue(masked);self.assertSolid(png)
    def test_录制循环独立配置跳转变化与清理(self):
        from playwright.sync_api import sync_playwright
        original_safe = record.safe_screenshot
        with tempfile.TemporaryDirectory(prefix='record-loop-test-') as temporary:
            directory = Path(temporary).resolve()/'执行记录/2026-11-30-教程补图'
            class Factory:
                def __enter__(inner):
                    # 复用本测试已启动的Playwright；只把生产headed参数改为headless。
                    class Chromium:
                        def launch_persistent_context(proxy, profile, **kwargs):
                            self.assertTrue(Path(profile).is_relative_to(directory/'browser-profiles'))
                            self.assertFalse(kwargs['headless'])
                            kwargs['headless'] = True
                            context = self.playwright.chromium.launch_persistent_context(profile, **kwargs)
                            context.route('**/*',lambda route: route.continue_() if route.request.url.startswith(self.base+'/') else route.abort())
                            context.pages[0].goto(self.base+'/')
                            return context
                    return SimpleNamespace(chromium=Chromium())
                def __exit__(inner,*args):
                    pass
            calls = []
            def sample(page, latched=False):
                png,masked,reason = original_safe(page,latched,local_test=True)
                calls.append(masked)
                if len(calls) == 1:
                    page.evaluate("document.body.style.background='#0011ff'")
                elif len(calls) == 2:
                    page.goto(self.base+'/api%2Dtoken')
                else:
                    page.close()
                return png,masked,reason
            with patch('playwright.sync_api.sync_playwright',return_value=Factory()), patch.object(record,'safe_screenshot',side_effect=sample):
                result = record.record(SimpleNamespace(record_dir=str(directory), interval=.05, threshold=.012))
            self.assertEqual(calls,[False,False,True])
            self.assertEqual(len(result['截图']),3)
            self.assertTrue(result['临时配置已删除'])
            self.assertFalse(list((directory/'browser-profiles').iterdir()))
            self.assertEqual([x['触发'] for x in result['截图']],['页面跳转或新标签','页面明显变化','页面跳转或新标签'])
            self.assertSolid((directory/'browser-raw'/result['截图'][-1]['文件']).read_bytes())
            for entry in result['截图']:
                self.assertEqual((directory/'browser-raw'/entry['文件']).stat().st_mode & 0o777,0o600)
            self.assertEqual(len(list(directory.glob('browser-session-*.json'))),1)

    def test_登录标签锁定而新标签共享会话可拍普通页(self):
        self.page.goto(self.base+'/login')
        # 只在本地虚构站点种入演示cookie，不登录外部账号。
        self.context.add_cookies([{'name':'fictional_session','value':'fictional-only','url':self.base}])
        png,locked,_ = record.safe_screenshot(self.page,local_test=True)
        self.assertTrue(locked);self.assertSolid(png)
        self.page.goto(self.base+'/')
        old,masked,_ = record.safe_screenshot(self.page,latched=locked,local_test=True)
        self.assertTrue(masked);self.assertSolid(old)
        new_page = self.context.new_page()
        try:
            new_page.goto(self.base+'/')
            self.assertIn('fictional_session=fictional-only',new_page.evaluate('document.cookie'))
            new,masked,_ = record.safe_screenshot(new_page,latched=False,local_test=True)
            self.assertFalse(masked)
            with Image.open(BytesIO(new)) as picture:
                self.assertGreater(len(picture.getcolors(picture.width*picture.height)),1)
        finally:
            new_page.close()
            self.context.clear_cookies()

    def test_明显变化检测(self):
        a = self.capture()[0]
        self.page.evaluate("document.body.style.background='#0011ff'")
        b = record.safe_screenshot(self.page,local_test=True)[0]
        self.assertFalse(record.changed(a,a,.012));self.assertTrue(record.changed(a,b,.012))

class PickTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='browser-tools-test-')
        self.root = Path(self.temporary.name).resolve()
        self.raw = self.root/'browser-raw';self.raw.mkdir()
        self.output = self.root/'repo/docs/tutorials/images';self.output.mkdir(parents=True)
        self.old_root = pick.ROOT;pick.ROOT = self.root/'repo'
        Image.new('RGB',(100,80),'red').save(self.raw/'fictional.png')
        self.item = {'source':'fictional.png','output':'cloudflare-account-ready.png','crop':[10,10,60,50],
                     'masks':[[20,20,10,10]],'reviewed':True,'reviewed_fields':list(pick.FIELDS)}
    def tearDown(self):
        pick.ROOT = self.old_root;self.temporary.cleanup()
    def run_pick(self):
        return pick.prepare({'version':1,'items':[self.item]},self.raw,self.output)
    def test_原图坐标打码再裁剪并保持纯色(self):
        prepared = self.run_pick()
        self.assertFalse(list(self.output.iterdir()))
        with Image.open(BytesIO(prepared[0][1])) as im:
            self.assertEqual(im.size,(60,50));self.assertEqual(im.getpixel((10,10)),(203,213,225))
            self.assertEqual(im.getpixel((9,10)),(255,0,0));self.assertFalse(im.info)
    def test_路径跳转拒绝(self):
        self.item['source']='../fictional.png'
        with self.assertRaises(ValueError):self.run_pick()
    def test_未复核或缺字段拒绝(self):
        self.item['reviewed']=False
        with self.assertRaises(ValueError):self.run_pick()
        self.item['reviewed']=True;self.item['reviewed_fields']=['邮箱']
        with self.assertRaises(ValueError):self.run_pick()
    def test_越界及未约定输出拒绝(self):
        self.item['masks']=[[99,0,2,3]]
        with self.assertRaises(ValueError):self.run_pick()
        self.item['masks']=[];self.item['output']='links.json'
        with self.assertRaises(ValueError):self.run_pick()
    def test_符号链接拒绝(self):
        (self.raw/'fake.png').symlink_to(self.raw/'fictional.png');self.item['source']='fake.png'
        with self.assertRaises(ValueError):self.run_pick()
    def test_命令默认预检写入及覆盖保护(self):
        manifest = self.root/'manifest.json'
        manifest.write_text(json.dumps({'version':1,'items':[self.item]}))
        argv = ['pick_and_mask.py',str(manifest),'--raw-dir',str(self.raw)]
        with patch.object(sys,'argv',argv), redirect_stdout(StringIO()):
            pick.main()
        self.assertFalse(list(self.output.iterdir()))
        with patch.object(sys,'argv',argv+['--write']), redirect_stdout(StringIO()):
            pick.main()
        target = self.output/'cloudflare-account-ready.png'
        before = target.read_bytes()
        with patch.object(sys,'argv',argv+['--write']), self.assertRaises(SystemExit):
            pick.main()
        self.assertEqual(target.read_bytes(),before)
        self.item['masks']=[[10,10,60,50]]
        manifest.write_text(json.dumps({'version':1,'items':[self.item]}))
        with patch.object(sys,'argv',argv+['--write','--replace']), redirect_stdout(StringIO()):
            pick.main()
        self.assertNotEqual(target.read_bytes(),before)

    def test_无打码必须说明无个人信息(self):
        self.item['masks']=[]
        with self.assertRaises(ValueError):self.run_pick()
        self.item.update(no_personal_information=True,reason='本地虚构纯色样本，无个人信息')
        self.assertEqual(len(self.run_pick()),1)

if __name__=='__main__':
    unittest.main(verbosity=2)
