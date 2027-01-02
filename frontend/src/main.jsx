
import React from "react";
import { createRoot } from "react-dom/client";
import App from "./app/App";
import { ConfirmationProvider } from "./components/ConfirmationProvider";

createRoot(
  document.getElementById("root")
).render(<ConfirmationProvider><App /></ConfirmationProvider>);
