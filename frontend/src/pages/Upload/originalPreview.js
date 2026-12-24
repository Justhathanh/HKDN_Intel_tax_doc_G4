// Original downloads may use application/octet-stream instead of their stored MIME.
// Only allow the known preview formats; never create a URL for XML.
const supported = new Set([
  "application/pdf", "image/jpeg", "image/png", "application/xml", "text/xml",
]);
const binary = "application/octet-stream";
const normalize = (value) => (value || "").split(";")[0].trim().toLowerCase();
const isXml = (mime) => mime === "application/xml" || mime === "text/xml";

export async function prepareOriginalPreview(blob, declaredMime) {
  const mime = normalize(declaredMime);
  const responseMime = normalize(blob.type);
  if (!supported.has(mime)) {
    throw new Error("Định dạng này không hỗ trợ xem trước.");
  }
  if (responseMime !== mime && responseMime !== binary &&
      !(isXml(mime) && isXml(responseMime))) {
    throw new Error("Kiểu dữ liệu file gốc không khớp. Không hiển thị bản xem trước.");
  }

  if (isXml(mime)) {
    // Render the bytes as inert text in React <pre>, never parse/execute the XML.
    // Malformed XML can still be inspected by the Requester.
    const content = await blob.text();
    if (!content.trimStart().startsWith("<") || content.includes("\0")) {
      throw new Error("Nội dung file không giống XML dạng văn bản. Không hiển thị bản xem trước.");
    }
    return { mime, content };
  }

  if (responseMime === binary) {
    const bytes = new Uint8Array(await blob.slice(0, 1024).arrayBuffer());
    const hasPrefix = (signature) => signature.every((byte, i) => bytes[i] === byte);
    const valid = mime === "application/pdf"
      ? new TextDecoder("ascii").decode(bytes).includes("%PDF-")
      : mime === "image/png"
        ? hasPrefix([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
        : mime === "image/jpeg" && hasPrefix([0xff, 0xd8, 0xff]);
    if (!valid) throw new Error("Chữ ký file gốc không hợp lệ. Không hiển thị bản xem trước.");
    return { mime, blob: blob.slice(0, blob.size, mime) };
  }

  return { mime, blob };
}
