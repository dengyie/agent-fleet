import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  isEditableEventTarget,
  SHORTCUT_GROUPS,
  shouldOpenShortcutsModal,
} from "../src/components/ui/keyboardShortcuts.ts";

describe("isEditableEventTarget", () => {
  it("returns true for input, textarea, select, and contenteditable targets", () => {
    assert.equal(isEditableEventTarget({ tagName: "INPUT" }), true);
    assert.equal(isEditableEventTarget({ tagName: "textarea" }), true);
    assert.equal(isEditableEventTarget({ tagName: "Select" }), true);
    assert.equal(isEditableEventTarget({ tagName: "DIV", isContentEditable: true }), true);
    assert.equal(
      isEditableEventTarget({
        tagName: "DIV",
        getAttribute: (name: string) => (name === "contenteditable" ? "true" : null),
      }),
      true
    );
  });

  it("returns false for non-editable targets and nullish values", () => {
    assert.equal(isEditableEventTarget(null), false);
    assert.equal(isEditableEventTarget(undefined), false);
    assert.equal(isEditableEventTarget({ tagName: "BUTTON" }), false);
    assert.equal(
      isEditableEventTarget({
        tagName: "DIV",
        getAttribute: (name: string) => (name === "contenteditable" ? "false" : null),
      }),
      false
    );
  });
});

describe("shouldOpenShortcutsModal", () => {
  it("opens only on unmodified '?' outside editable elements", () => {
    assert.equal(shouldOpenShortcutsModal({ key: "?", target: { tagName: "BODY" } }), true);
    assert.equal(shouldOpenShortcutsModal({ key: "/", target: { tagName: "BODY" } }), false);
    assert.equal(
      shouldOpenShortcutsModal({ key: "?", ctrlKey: true, target: { tagName: "BODY" } }),
      false
    );
    assert.equal(
      shouldOpenShortcutsModal({ key: "?", metaKey: true, target: { tagName: "BODY" } }),
      false
    );
    assert.equal(
      shouldOpenShortcutsModal({ key: "?", altKey: true, target: { tagName: "BODY" } }),
      false
    );
    assert.equal(shouldOpenShortcutsModal({ key: "?", target: { tagName: "INPUT" } }), false);
    assert.ok(SHORTCUT_GROUPS.length >= 3);
  });
});
