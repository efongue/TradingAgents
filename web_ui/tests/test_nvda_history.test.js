import test from "node:test";
import assert from "node:assert/strict";

import {
  getDecisionTone,
  formatDecisionLabel,
  getDecisionStrength,
} from "../src/decisionUtils.js";
import { getCompanyName } from "../src/companyNames.js";

test("NVDA History items integrity and formatters", async () => {
  const response = await fetch("http://127.0.0.1:8787/api/history");
  assert.equal(response.status, 200);
  const { items: historyData } = await response.json();
  const nvdaItems = historyData.filter((item) => item.ticker === "NVDA");

  assert.ok(nvdaItems.length > 0, "NVDA items must exist in history");

  for (const item of nvdaItems) {
    assert.equal(item.ticker, "NVDA");
    assert.ok(item.id, "id must be present");
    assert.ok(item.created_at, "created_at must be present");

    const tone = getDecisionTone(item.display_decision);
    assert.ok(["positive", "negative", "neutral"].includes(tone));

    const label = formatDecisionLabel(item.display_decision);
    assert.ok(typeof label === "string" && label.length > 0);

    const strength = getDecisionStrength(item.display_decision);
    assert.ok(strength && typeof strength.level === "number");

    const company = getCompanyName(item.ticker);
    assert.equal(company, "NVIDIA Corporation");

    // Check execution levels if present
    if (item.execution_levels) {
      assert.ok(typeof item.execution_levels.entry_price === "number");
      assert.ok(typeof item.execution_levels.target_price === "number");
      assert.ok(typeof item.execution_levels.stop_loss === "number");
    }
  }
});
