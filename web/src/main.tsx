import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles/tokens.css";
import "./styles/app.css";
import "highlight.js/styles/github-dark.css";

const container = document.getElementById("root");
if (!container) throw new Error("SAGE root element is missing");

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
