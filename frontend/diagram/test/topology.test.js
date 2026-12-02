import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import {
  CARD, dropParent, EMPTY, layout, moveBlock, removeNode, setParent, updateNode, withPositions,
} from "../src/topology.js";

const block = (id, patch = {}) => ({ id, free: false, collapsed: false, ...patch });
const feed = (parent, child) => ({ parent, child });
const house = {
  ...EMPTY,
  nodes: ["grid", "supply", "main", "rcd1", "rcd2", "freezer"].map(id => block(id)),
  feeds: [feed("grid", "main"), feed("main", "rcd1"), feed("main", "rcd2"),
    feed("rcd1", "freezer")],
  meters: [{ entity_id: "sensor.rcd1", node_id: "rcd1", on_feed: true }],
};

test("layouts independent roots and centres sibling branches under their parent", () => {
  const positions = layout(house);
  assert.equal(positions.size, 6);
  assert.equal(positions.get("grid").y, positions.get("supply").y);
  assert.notEqual(positions.get("grid").x, positions.get("supply").x);
  assert.equal(positions.get("rcd1").y, positions.get("rcd2").y);
  assert.equal(positions.get("main").x, (positions.get("rcd1").x + positions.get("rcd2").x) / 2);
  assert.ok(positions.get("freezer").y > positions.get("rcd1").y);
  const saved = withPositions(house);
  assert.equal(saved.nodes.find(node => node.id === "main").y, positions.get("main").y);
});

test("collapse hides descendants, preserves connections, and exports their coordinates", () => {
  const collapsed = updateNode(house, "rcd1", { collapsed: true });
  assert.equal(layout(collapsed).has("freezer"), false);
  assert.deepEqual(collapsed.feeds, house.feeds);
  const overlaid = withPositions(collapsed);
  assert.ok(Number.isInteger(overlaid.nodes.find(node => node.id === "freezer").y));
});

test("reparents a subtree by snapping and rejects feedback", () => {
  const positions = layout(house);
  const supply = positions.get("supply");
  const dropPoint = { x: supply.x + CARD.width / 2, y: supply.y + CARD.height + 24 };
  assert.equal(dropParent(house, positions, dropPoint, "rcd1"), "supply");
  const moved = moveBlock(house, "rcd1", "supply", dropPoint, positions.get("rcd1"));
  assert.ok(moved.feeds.some(item => item.parent === "supply" && item.child === "rcd1"));
  assert.ok(moved.feeds.some(item => item.parent === "rcd1" && item.child === "freezer"));
  assert.deepEqual(moved.meters, house.meters);
  assert.equal(setParent(house, "rcd1", "freezer"), house);
});

test("free placement moves position anchors within the branch", () => {
  const diagram = updateNode(house, "freezer", { free: true, x: -180, y: 712 });
  const positions = layout(diagram);
  const old = positions.get("rcd1");
  const moved = moveBlock(diagram, "rcd1", "", { x: old.x + 240, y: old.y - 100 }, old);
  assert.deepEqual(moved.feeds, house.feeds);
  assert.deepEqual(layout(moved).get("freezer"), { x: 60, y: 612 });
});

test("disconnecting an edge keeps its meter and deleting a block reconnects its children", () => {
  const disconnected = setParent(house, "rcd1", "");
  assert.equal(disconnected.meters[0].on_feed, false);
  assert.equal(disconnected.meters[0].node_id, "rcd1");
  const deleted = removeNode(house, "main");
  assert.deepEqual(deleted.feeds, [feed("rcd1", "freezer"), feed("grid", "rcd1"), feed("grid", "rcd2")]);
  assert.deepEqual(deleted.meters, house.meters);
});

test("Spanish contains the same editor copy and block types as English", async () => {
  const messages = async locale =>
    JSON.parse(await readFile(new URL(`../translations/${locale}.json`, import.meta.url), "utf8"));
  const [en, es] = await Promise.all([messages("en"), messages("es")]);
  assert.deepEqual(Object.keys(es), Object.keys(en));
  assert.deepEqual(Object.keys(es.types), Object.keys(en.types));
});

test("surge_protector and inverter accept multiple inputs while ordinary nodes stay single-parent", () => {
  const diagram = {
    ...EMPTY,
    nodes: [
      block("icp", { type: "main_switch" }),
      block("pv", { type: "solar_panels" }),
      block("rcd_fv", { type: "rcd" }),
      block("surge", { type: "surge_protector" }),
      block("inv", { type: "inverter" }),
      block("bus", { type: "junction" }),
      block("breaker", { type: "breaker" }),
    ],
    feeds: [feed("icp", "surge"), feed("pv", "inv"), feed("icp", "bus"), feed("icp", "breaker")],
  };
  const withSurge = setParent(diagram, "surge", "rcd_fv");
  assert.equal(withSurge.feeds.filter(item => item.child === "surge").length, 2);
  const withInv = setParent(withSurge, "inv", "rcd_fv");
  assert.equal(withInv.feeds.filter(item => item.child === "inv").length, 2);
  const withBus = setParent(withInv, "bus", "rcd_fv");
  assert.equal(withBus.feeds.filter(item => item.child === "bus").length, 2);
  const singleBreaker = setParent(withBus, "breaker", "rcd_fv", { sourceHandle: "right", targetHandle: "left" });
  assert.deepEqual(
    singleBreaker.feeds.filter(item => item.child === "breaker"),
    [{ parent: "rcd_fv", child: "breaker", source_handle: "right", target_handle: "left" }],
  );
  const blockedPv = setParent(singleBreaker, "pv", "inv");
  assert.equal(blockedPv.feeds.some(item => item.child === "pv"), false);
});
