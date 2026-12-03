
import React from "react";
import { Outlet } from "react-router-dom";
import Sidebar from "./Sidebar";
import Header from "./Header";
import "../styles/layout.css";

export default function MainLayout() {
  return (
    <div className="app-layout">
      <Sidebar />

      <div className="main-container">
        <Header />

        <div className="page-content">
          <Outlet />
        </div>
      </div>
    </div>
  );
}
