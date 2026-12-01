import AppKit
import Foundation

final class Delegate: NSObject, NSApplicationDelegate {
    var process: Process?
    var state: URL!
    var python: URL!
    var script: URL!
    var directory: URL!
    var background = CommandLine.arguments.contains("--background")
    var opened = false
    var ticks = 0
    var timer: Timer?
    var loginItem: NSMenuItem!
    var installationEnvironment: [String:String] = [:]
    func applicationDidFinishLaunching(_ notification: Notification) {
        let bundle = Bundle.main.bundleURL
        let resources = bundle.appendingPathComponent("Contents/Resources")
        let brand = (try? JSONSerialization.jsonObject(with: Data(contentsOf: resources.appendingPathComponent("brand.json")))) as? [String:Any] ?? [:]
        var env = ProcessInfo.processInfo.environment
        if let metadata = NSDictionary(contentsOfFile: bundle.path+".installation.plist") as? [String:String] {
            for (key,variable) in [("data_dir","FAMILY_HEALTH_DATA_DIR"),("launch_label","FAMILY_HEALTH_LAUNCH_LABEL"),("port","FAMILY_HEALTH_PORT")] {
                if env[variable] == nil, let value=metadata[key] { env[variable]=value; installationEnvironment[variable]=value }
            }
        }
        directory = URL(fileURLWithPath: env["FAMILY_HEALTH_DATA_DIR"] ?? (NSHomeDirectory()+"/Library/Application Support/"+(brand["data_directory"] as? String ?? "FamilyHealthRecords")))
        state = directory.appendingPathComponent("desktop-runtime.json")
        #if arch(arm64)
        let arch = "arm64"
        #else
        let arch = "x86_64"
        #endif
        python = resources.appendingPathComponent("python-"+arch+"/bin/python3")
        script = resources.appendingPathComponent("app/desktop_runtime.py")
        let appMenu = NSMenu()
        let root = NSMenuItem(); appMenu.addItem(root)
        let menu = NSMenu(); root.submenu = menu
        menu.addItem(withTitle: "打开", action: #selector(openPage), keyEquivalent: "o").target = self
        loginItem = menu.addItem(withTitle: "开机自动启动", action: #selector(toggleLogin), keyEquivalent: "")
        loginItem.target = self
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "退出", action: #selector(quit), keyEquivalent: "q").target = self
        NSApplication.shared.mainMenu = appMenu
        let p = makeProcess("serve")
        do { try p.run(); process=p }
        catch { failure(); return }
        timer=Timer.scheduledTimer(withTimeInterval: 0.2,repeats: true) { [weak self] _ in self?.poll() }
    }
    func makeProcess(_ command: String) -> Process {
        let p=Process(); p.executableURL=python
        p.arguments=["-B",script.path,"--app-path",Bundle.main.bundleURL.path,"--data-dir",directory.path,command]
        var env=ProcessInfo.processInfo.environment
        env.merge(installationEnvironment) { current,_ in current }
        env["FAMILY_HEALTH_APP_PATH"]=Bundle.main.bundleURL.path
        env["FAMILY_HEALTH_LAUNCHER_PID"]=String(getpid())
        env["PYTHONNOUSERSITE"]="1"; env["PYTHONDONTWRITEBYTECODE"]="1"
        env.removeValue(forKey:"PYTHONHOME"); env.removeValue(forKey:"PYTHONPATH")
        // GUI apps have a narrow PATH; include ordinary user CLI locations without shell startup files.
        env["PATH"]="/opt/homebrew/bin:/usr/local/bin:"+NSHomeDirectory()+"/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment=env; p.standardOutput=FileHandle.nullDevice; p.standardError=FileHandle.nullDevice
        return p
    }
    func poll() {
        ticks += 1
        if let data=try? Data(contentsOf:state), let item=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any], let pid=item["pid"] as? Int, kill(Int32(pid),0)==0 {
            if !opened {
                opened=true
                if background, let launcher=item["launcher_pid"] as? Int, launcher != Int(getpid()) {
                    timer?.invalidate(); NSApplication.shared.terminate(nil); return
                }
                if !background { openPage() }; timer?.invalidate()
            }
            return
        }
        if ticks>300 || (process?.isRunning==false && process?.terminationStatus != 0) { failure() }
    }
    func failure() {
        timer?.invalidate()
        if ProcessInfo.processInfo.environment["FAMILY_HEALTH_INSTALLING"] == "1" {
            if process?.isRunning == true { process?.terminate() }
            exit(1)
        }
        let alert=NSAlert(); alert.messageText="应用没有启动成功"
        alert.informativeText="请检查端口是否被占用，或重新安装。升级迁移失败时请运行安装脚本恢复上一版。"
        alert.runModal(); NSApplication.shared.terminate(nil)
    }
    @objc func openPage() {
        guard let data=try? Data(contentsOf:state), let item=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any], let url=item["url"] as? String, let target=URL(string:url) else { return }
        NSWorkspace.shared.open(target)
    }
    @objc func toggleLogin() {
        let p=makeProcess("login-status"); let pipe=Pipe(); p.standardOutput=pipe
        do {
            try p.run(); p.waitUntilExit()
            let data=pipe.fileHandleForReading.readDataToEndOfFile()
            let item=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any]
            let enabled=item?["enabled"] as? Bool ?? false
            let update=makeProcess(enabled ? "login-off":"login-on")
            try update.run(); update.waitUntilExit()
            if update.terminationStatus==0 { loginItem.state=enabled ? .off:.on }
            else { let alert=NSAlert(); alert.messageText="登录项设置失败"; alert.runModal() }
        } catch { failure() }
    }
    @objc func quit() { NSApplication.shared.terminate(nil) }
    func applicationShouldHandleReopen(_ sender:NSApplication,hasVisibleWindows flag:Bool)->Bool { openPage(); return false }
    func applicationWillTerminate(_ notification:Notification) {
        guard let data=try? Data(contentsOf:state), let item=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any], let owner=item["launcher_pid"] as? Int, owner == Int(getpid()) else { return }
        let p=makeProcess("stop"); try? p.run(); p.waitUntilExit()
    }
}
let application=NSApplication.shared
let delegate=Delegate(); application.delegate=delegate
application.setActivationPolicy(.regular)
application.run()
