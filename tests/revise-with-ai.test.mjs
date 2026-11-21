import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const reviewJsPath = path.resolve("src/web/static/review.js");
const reviewJsSource = fs.readFileSync(reviewJsPath, "utf8");

test("review.js rwReviseBtn checks data.status === 'failed' and non-empty revisedText before clearing prompt", () => {
  // Ensure rwReviseBtn validates both data.status/data.result.status AND non-empty text
  assert.match(reviewJsSource, /data\.status === "failed" \|\| \(data\.result && data\.result\.status === "failed"\)/);
  assert.match(reviewJsSource, /const revisedText = \(data\.version\?\.text \|\| data\.result\?\.draft_text \|\| ""\)\.trim\(\);/);
  assert.match(reviewJsSource, /if \(!revisedText\) \{\s*throw new Error\("AI provider returned an empty revision\."\);\s*\}/);

  // Ensure rwRevisionInput is cleared ONLY after validation, inside the same-image check
  const reviseStart = reviewJsSource.indexOf("let revisionInFlightImageId = null;");
  const reviseEnd = reviewJsSource.indexOf("if (rwSaveDraftBtn)");
  assert.ok(reviseStart > 0 && reviseEnd > reviseStart);
  const block = reviewJsSource.slice(reviseStart, reviseEnd);

  const emptyCheckIdx = block.indexOf("if (!revisedText)");
  const clearPromptIdx = block.indexOf('if (rwRevisionInput) rwRevisionInput.value = "";');
  assert.ok(emptyCheckIdx > 0, "empty revisedText check must exist");
  assert.ok(clearPromptIdx > emptyCheckIdx, "rwRevisionInput must only be cleared after revisedText validation");

  // Ensure duplicate-submission and stale-response guards exist
  assert.match(block, /if \(revisionInFlightImageId === img\.id\) return;/);
  assert.match(block, /const mySeq = \+\+revisionRequestSeq;/);
  assert.match(block, /if \(mySeq !== revisionRequestSeq\) return;/);
});

test("review.js populateReviewVersionsDropdown prefers latest successful non-empty version over failed version", () => {
  assert.match(
    reviewJsSource,
    /const latestSuccessful = \[\.\.\.versions\]\.reverse\(\)\.find\(\s*v => v && v\.status === "success" && \(v\.text \|\| ""\)\.trim\(\)\.length > 0\s*\);/
  );
  assert.match(reviewJsSource, /if \(!isAltTextDirty\)/);
  assert.match(reviewJsSource, /if \(!isActivelyFocused && !hasUnsavedEdits\)/);
});

test("review.js triggerAltTextGeneration guards duplicate requests and empty drafts", () => {
  assert.match(reviewJsSource, /let generationInFlightImageId = null;/);
  assert.match(reviewJsSource, /if \(generationInFlightImageId === img\.id\) return;/);
  assert.match(reviewJsSource, /const generatedText = \(data\.version\?\.text \|\| data\.result\?\.draft_text \|\| ""\)\.trim\(\);/);
  assert.match(reviewJsSource, /if \(!generatedText\) \{\s*throw new Error\("AI provider returned an empty alt-text draft\."\);\s*\}/);
});
