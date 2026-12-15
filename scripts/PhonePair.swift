import AppKit
import CoreImage
import Foundation

// Only the child process receives the invitation, over stdin. Never log its value.
guard let url = readLine(), url.contains("/owner#ticket="),
      let qr = CIFilter(name:"CIQRCodeGenerator") else { exit(2) }
qr.setValue(Data(url.utf8), forKey:"inputMessage")
qr.setValue("M", forKey:"inputCorrectionLevel")
guard let code=qr.outputImage else { exit(2) }
let side = Int(code.extent.width)
let factor = max(4, 352 / side)
let enlarged = code.transformed(by: CGAffineTransform(scaleX:CGFloat(factor), y:CGFloat(factor)))
guard let cg = CIContext().createCGImage(enlarged, from: enlarged.extent) else { exit(2) }
if CommandLine.arguments.contains("--test") { exit(0) }

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let frame=NSRect(x:0,y:0,width:480,height:598)
let win=NSWindow(contentRect:frame,styleMask:[.titled,.closable],backing:.buffered,defer:false)
win.isReleasedWhenClosed=false
win.level = .floating
win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
win.title="Hermes  ·  手机配对"
let sharedOnce=CommandLine.arguments.contains("--remote-once")
win.sharingType = sharedOnce ? .readOnly : .none
if sharedOnce { win.title = "Hermes  ·  此次配对码可在远程画面中显示" }
let view=NSView(frame:frame)
win.contentView=view
view.wantsLayer=true
view.layer?.backgroundColor=NSColor(srgbRed:0.03,green:0.085,blue:0.10,alpha:1).cgColor
@MainActor func label(_ text:String,_ pos:CGFloat,_ size:CGFloat,_ color:NSColor,_ weight:NSFont.Weight = .regular) -> NSTextField {
    let l=NSTextField(labelWithString:text)
    l.alignment = .center
    l.frame=NSRect(x:8,y:pos,width:464,height:size+11)
    l.font=NSFont.systemFont(ofSize:size,weight:weight)
    l.textColor=color
    view.addSubview(l)
    return l
}
let green=NSColor(srgbRed:0.51,green:0.93,blue:0.8,alpha:1)
let gray=NSColor(srgbRed:0.74,green:0.83,blue:0.84,alpha:1)
_ = label("用手机相机扫码",532,25,.white,.semibold)
_ = label("在常用浏览器中打开，配对后把页面收藏起来。",500,15,gray)
let bg=NSView(frame:NSRect(x:44,y:98,width:392,height:392))
bg.wantsLayer=true
bg.layer?.backgroundColor=NSColor.white.cgColor
bg.layer?.cornerRadius=16
view.addSubview(bg)
let s=CGFloat(side*factor)
let iv=NSImageView(frame:NSRect(x:(392-s)/2,y:(392-s)/2,width:s,height:s))
iv.image=NSImage(cgImage:cg,size:NSSize(width:s,height:s))
bg.addSubview(iv)
let status=label("仅供本人配对，请勿转发或截屏。",53,16,green,.medium)
_ = label("单次有效。关闭窗口即取消本次配对邀请。",24,13,gray)
let stop=Date().addingTimeInterval(300)
let signature = readLine() ?? ""
let hint = label("请在手机上查看配对结果",280,21,.white,.semibold)
hint.isHidden = true
let folder=FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Jesnieco Voice")
let record=folder.appendingPathComponent("owner-invite.json")
var finished=false
let timer=Timer.scheduledTimer(withTimeInterval:1,repeats:true) { t in
    MainActor.assumeIsolated {
    if !win.isVisible { app.terminate(nil); return }
    let remain=max(0,Int(stop.timeIntervalSinceNow))
    if finished { return }
    if remain==0 || (try? String(contentsOf:record,encoding:.utf8).contains(signature)) != true {
        bg.isHidden=true
        finished=true
        status.stringValue="本次二维码已失效"
        hint.isHidden = false
        DispatchQueue.main.asyncAfter(deadline:.now()+4){app.terminate(nil)}
        return
    }
    status.stringValue="仅限本人使用   ·   还剩 \(remain) 秒"
    }
}
if let screen=NSScreen.screens.first(where: { $0.frame.contains(NSEvent.mouseLocation) }) ?? NSScreen.main {
    let area=screen.visibleFrame
    win.setFrameOrigin(NSPoint(x:area.midX-win.frame.width/2,y:area.midY-win.frame.height/2))
} else {
    win.center()
}
app.activate(ignoringOtherApps:true)
win.makeKeyAndOrderFront(nil)
win.orderFrontRegardless()
app.run()
