import test from "node:test";
import assert from "node:assert/strict";
import { prepareOriginalPreview } from "../src/pages/Upload/originalPreview.js";

const attachment = (content) => new Blob([content], { type: "application/octet-stream" });

test("generic XML attachment renders exact inert source text", async () => {
  const xml = '<?xml version="1.0"?><HD><MST>0108877665</MST></HD>';
  assert.deepEqual(await prepareOriginalPreview(attachment(xml), "application/xml"), {
    mime: "application/xml", content: xml,
  });
});

test("XML aliases are compatible and malformed markup remains inspectable", async () => {
  const xml = "<HD><MST>";
  const prepared = await prepareOriginalPreview(new Blob([xml], { type: "text/xml" }), "application/xml");
  assert.equal(prepared.content, xml);
});

test("generic non-XML binary or ordinary text is rejected as XML", async () => {
  await assert.rejects(prepareOriginalPreview(attachment("ordinary text"), "application/xml"));
  await assert.rejects(prepareOriginalPreview(attachment(new Uint8Array([0, 255, 1])), "application/xml"));
});

test("unexpected content type is rejected instead of being retyped", async () => {
  await assert.rejects(prepareOriginalPreview(new Blob(["<HD/>"], { type: "text/html" }), "application/xml"));
  await assert.rejects(prepareOriginalPreview(attachment("<HD/>"), "text/html"));
});

test("generic PDF, PNG and JPEG require their matching signatures", async () => {
  const examples = [
    ["application/pdf", "%PDF-1.7"],
    ["image/png", new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])],
    ["image/jpeg", new Uint8Array([0xff, 0xd8, 0xff])],
  ];
  for (const [mime, signature] of examples) {
    const result = await prepareOriginalPreview(attachment(signature), mime);
    assert.equal(result.blob.type, mime);
    assert.deepEqual(await result.blob.arrayBuffer(), await attachment(signature).arrayBuffer());
    await assert.rejects(prepareOriginalPreview(attachment("wrong"), mime));
  }
});

test("matching image and PDF response MIME retain the original blob", async () => {
  for (const mime of ["application/pdf", "image/jpeg", "image/png"]) {
    const blob = new Blob(["example"], { type: mime });
    assert.equal((await prepareOriginalPreview(blob, mime)).blob, blob);
  }
});
