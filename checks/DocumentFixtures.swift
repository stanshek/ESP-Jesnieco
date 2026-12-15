import Foundation
import AppKit
import CoreGraphics
import CoreText
import PDFKit

let samples = ["测试合同 2026","中文识别 上海办公室","Document 3194"]

func sample(_ context: CGContext, _ strings: [String]) {
    let attrs: [NSAttributedString.Key:Any] = [.font: NSFont(name: "PingFangSC-Regular",size: 36)!,
                                              .foregroundColor: NSColor.black]
    for i in strings.indices {
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: strings[i], attributes: attrs))
        context.textPosition = CGPoint(x: 45,y: 640-80*i)
        CTLineDraw(line,context)
    }
}

func scan(_ strings: [String]) -> CGImage {
    let imageContext = CGContext(data:nil,width:1200,height:1600,bitsPerComponent:8,bytesPerRow:0,
                                 space:CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    imageContext.setFillColor(gray:1,alpha:1)
    imageContext.fill(CGRect(x:0,y:0,width:1200,height:1600))
    imageContext.scaleBy(x:2,y:2)
    sample(imageContext, strings)
    return imageContext.makeImage()!
}

func generate(_ name: String, count: Int, scanned: (Int) -> Bool = { _ in false },
              lines: (Int) -> [String] = { _ in samples }) {
    var box = CGRect(x:0,y:0,width:600,height:800)
    let context = CGContext(URL(fileURLWithPath: name) as CFURL, mediaBox:&box, nil)!
    for page in 1...count {
        context.beginPDFPage(nil)
        if scanned(page) { context.draw(scan(lines(page)), in:box) } else { sample(context, lines(page)) }
        context.endPDFPage()
    }
    context.closePDF()
}
generate("sample.pdf", count:1)
generate("two.pdf", count:2)
generate("image.pdf", count:1, scanned:{ _ in true })
generate("scan.pdf", count:3, scanned:{ _ in true }) { page in
    page == 3 ? ["蓝鲸项目 4186"] : samples
}
generate("fullscan.pdf", count:12, scanned:{ _ in true }) { page in
    page == 12 ? ["灯塔计划 8461"] : ["扫描档案 \(2000 + page)"]
}
let mixed = [samples, ["档案图片 2759"], ["混合文档 4908"], ["天文台编号 6513"]]
generate("mixed.pdf", count:mixed.count, scanned:{ $0.isMultiple(of: 2) }) { page in
    mixed[page-1]
}
generate("pages.pdf", count:151, lines:{ page in
    page == 151 ? samples + ["深海基地 7305"] : samples
})
let pdf = PDFDocument(url:URL(fileURLWithPath:"sample.pdf"))!
let opts: [PDFDocumentWriteOption:Any] = [.userPasswordOption:"synthetic",.ownerPasswordOption:"offline-test"]
if !pdf.write(to: URL(fileURLWithPath:"locked.pdf"),withOptions:opts) { exit(1) }
