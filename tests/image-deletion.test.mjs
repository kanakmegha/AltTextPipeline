import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const reviewHtml = fs.readFileSync(path.resolve("src/web/static/review.html"), "utf8");
const reviewJs = fs.readFileSync(path.resolve("src/web/static/review.js"), "utf8");

test("review.html renders Delete Image action and permanent deletion confirmation modal", () => {
  assert.match(reviewHtml, /id="rwDeleteImageBtn"/);
  assert.match(reviewHtml, /id="deleteImageModal"/);
  assert.match(reviewHtml, /Delete this image permanently\?/);
  assert.match(
    reviewHtml,
    /This will permanently delete the extracted image and its associated alt-text versions and image-specific data\. This action cannot be undone\./
  );
  assert.match(reviewHtml, /id="deleteImageThumb"/);
  assert.match(reviewHtml, /id="deleteImagePage"/);
  assert.match(reviewHtml, /id="deleteImageCaption"/);
  assert.match(reviewHtml, /id="deleteImageCancelBtn"/);
  assert.match(reviewHtml, /id="deleteImageConfirmBtn"/);
});

test("review.js guards duplicate deletes, updates counts/neighbor selection, and prevents stale-poll resurrection", () => {
  assert.match(reviewJs, /const deletedImageIds = new Set\(\);/);
  assert.match(reviewJs, /if \(deleteInFlightImageId === targetId\) return;/);
  assert.match(reviewJs, /method:\s*"DELETE"/);
  assert.match(reviewJs, /deletedImageIds\.add\(targetId\)/);
  assert.match(reviewJs, /currentImages = currentImages\.filter\(img => img && img\.id !== targetId\)/);
  assert.match(reviewJs, /!deletedImageIds\.has\(img\.id\)/);
  assert.match(reviewJs, /updateHeaderCounts\(\);\s*updateOverallProgress\(\);\s*await renderReviewWorkspace\(\);/);
});

test("review.js preserves unsaved edits during progressive image arrivals", () => {
  assert.match(reviewJs, /if \(!isActivelyFocused && !hasUnsavedEdits\)\s*\{\s*renderReviewWorkspace\(\);\s*\}/);
});

test("review.js disables all image-dependent controls when 0 images remain and supports Escape/focus restore", () => {
  assert.match(reviewJs, /function setImageControlsDisabled\(disabled\)/);
  assert.match(reviewJs, /setImageControlsDisabled\(true\)/);
  assert.match(reviewJs, /setImageControlsDisabled\(false\)/);
  assert.match(reviewJs, /e\.key === "Escape"/);
  assert.match(reviewJs, /function restoreFocusAfterDeleteModal\(\)/);
});
