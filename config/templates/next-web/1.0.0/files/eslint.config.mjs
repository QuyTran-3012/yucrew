import next from "eslint-config-next";
import boundaries from "./eslint.boundaries.mjs";

const config = [...next, ...boundaries];

export default config;
