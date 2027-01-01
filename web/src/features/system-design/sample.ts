import type {
  DesignAssumption,
  DesignComponent,
  DesignConnection,
  DesignDecision,
  DesignEndpoint,
  DesignLayout,
  DesignStack,
  DesignTable,
  Skill,
  SystemDesign,
} from "@/generated/contracts";

export const designSample: SystemDesign = {
  scope: "full",
  designer: "Claude",
  change_reason: "Add order management for the shop.",
  stack: [
    {
      id: "stack-next",
      name: "Next.js",
      version: "16.4",
      in_library: true,
      library_id: "library-next",
      reason: "The approved scaffold uses the existing web stack.",
    },
    {
      id: "stack-postgres",
      name: "PostgreSQL",
      version: "17",
      in_library: true,
      library_id: "library-postgres",
      reason: "Orders need durable relational storage.",
    },
  ],
  components: [
    { id: "component-orders-page", name: "Order page", responsibility: "Enter and view shop orders." },
    { id: "component-orders-api", name: "Orders API", responsibility: "Validate and persist order lines." },
    { id: "component-postgres", name: "PostgreSQL", responsibility: "Store orders and order lines." },
  ],
  connections: [
    {
      id: "connection-page-api",
      source: "component-orders-page",
      target: "component-orders-api",
      description: "Sends order details and receives the saved order.",
    },
    {
      id: "connection-api-db",
      source: "component-orders-api",
      target: "component-postgres",
      description: "Reads and writes order records.",
    },
  ],
  data: [
    {
      id: "table-orders",
      name: "orders",
      fields: [
        { id: "field-order-id", name: "id", type: "uuid", key: true },
        { id: "field-created", name: "created_at", type: "timestamp", key: false },
        { id: "field-status", name: "status", type: "text", key: false },
      ],
      relations: [],
    },
    {
      id: "table-order-items",
      name: "order_items",
      fields: [
        { id: "field-item-id", name: "id", type: "uuid", key: true },
        { id: "field-order-id-ref", name: "order_id", type: "uuid", key: false },
        { id: "field-product-id", name: "product_id", type: "uuid", key: false },
        { id: "field-quantity", name: "quantity", type: "integer", key: false },
        { id: "field-unit-price", name: "unit_price", type: "numeric", key: false },
      ],
      relations: [
        { id: "relation-order", table: "table-orders", description: "Each item belongs to one order." },
      ],
    },
  ],
  api: [
    {
      id: "endpoint-create-order",
      method: "POST",
      path: "/api/orders",
      input: "Order lines and quantities.",
      output: "The created order and its lines.",
      permission: "Only a person with shop write access.",
    },
    {
      id: "endpoint-list-orders",
      method: "GET",
      path: "/api/orders",
      input: "Page cursor and optional status.",
      output: "A page of orders.",
      permission: "Only a person with shop read access.",
    },
  ],
  layout: [
    { id: "layout-orders", path: "app/orders", responsibility: "Order entry and history page." },
    { id: "layout-api-orders", path: "app/api/orders", responsibility: "Order API handlers." },
  ],
  decisions: [
    {
      id: "decision-price",
      choice: "Store price on the order line",
      alternatives: "Rejected reading the current product price",
      reason: "A product price may change after the order is placed.",
    },
  ],
  assumptions: [
    { id: "assumption-access", text: "Staff can access the shop." },
    { id: "assumption-products", text: "The product catalogue already exists." },
  ],
};

function fill<T>(existing: readonly T[], count: number, make: (index: number) => T): T[] {
  return [
    ...existing,
    ...Array.from({ length: Math.max(0, count - existing.length) }, (_, i) => make(i + existing.length)),
  ];
}

const maxComponents = fill<DesignComponent>(designSample.components, 20, (i) => ({
  id: `component-${i + 1}`,
  name: `Component ${i + 1}`,
  responsibility: `Handles shop workflow area ${i + 1}.`,
}));
const maxConnections = fill<DesignConnection>(designSample.connections, 40, (i) => ({
  id: `connection-${i + 1}`,
  source: "component-orders-page",
  target: "component-orders-api",
  description: `Passes shop event ${i + 1} to the orders API.`,
}));
const maxTables = fill<DesignTable>(designSample.data, 30, (i) => ({
  id: `table-${i + 1}`,
  name: `shop_records_${i + 1}`,
  fields: [{ id: `field-${i + 1}`, name: "id", type: "uuid", key: true }],
  relations: [],
}));
const maxEndpoints = fill<DesignEndpoint>(designSample.api, 60, (i) => ({
  id: `endpoint-${i + 1}`,
  method: "GET",
  path: `/api/shop-records/${i + 1}`,
  input: "A record identifier.",
  output: "The matching shop record.",
  permission: "Only a person with shop read access.",
}));
const maxLayout = fill<DesignLayout>(designSample.layout, 30, (i) => ({
  id: `layout-${i + 1}`,
  path: `app/shop/area-${i + 1}`,
  responsibility: `Shop feature area ${i + 1}.`,
}));
const maxDecisions = fill<DesignDecision>(designSample.decisions, 20, (i) => ({
  id: `decision-${i + 1}`,
  choice: `Choice ${i + 1}`,
  alternatives: `Rejected option ${i + 1}`,
  reason: `The selected option meets shop needs ${i + 1}.`,
}));
const maxAssumptions = fill<DesignAssumption>(designSample.assumptions, 20, (i) => ({
  id: `assumption-${i + 1}`,
  text: `Shop workflow assumption ${i + 1}.`,
}));
const maxStack = fill<DesignStack>(designSample.stack, 12, (i) => ({
  id: `stack-${i + 1}`,
  name: `Shop service ${i + 1}`,
  version: "1.0",
  in_library: false,
  library_id: null,
  reason: `Supports shop workflow ${i + 1}.`,
}));

export const maximalDesignSample = {
  ...designSample,
  stack: maxStack,
  components: maxComponents,
  connections: maxConnections,
  data: maxTables,
  api: maxEndpoints,
  layout: maxLayout,
  decisions: maxDecisions,
  assumptions: maxAssumptions,
} as unknown as SystemDesign;

export const droppedSkillsSample: Skill[] = [
  {
    id: "shop-extra",
    stage: "system_design",
    cli: "Claude",
    reason: "over_limit",
    sha256: "f".repeat(64),
    source: "plan",
  },
  {
    id: "shop-tax",
    stage: "system_design",
    cli: "Claude",
    reason: "over_limit",
    sha256: "e".repeat(64),
    source: "plan",
  },
];
