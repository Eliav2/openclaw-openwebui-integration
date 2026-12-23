import { mount } from "svelte";
import Snap from "./Snap.svelte";
import css from "../src/style.css?inline";
const style = document.createElement("style");
style.textContent = css;
document.head.append(style);
mount(Snap, { target: document.body });
