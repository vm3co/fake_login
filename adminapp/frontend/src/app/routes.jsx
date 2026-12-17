import { lazy } from "react";
import { Navigate } from "react-router-dom";

import AuthGuard from "./auth/AuthGuard";
import { authRoles } from "./auth/authRoles";

import Loadable from "./components/Loadable";
import MatxLayout from "./components/MatxLayout/MatxLayout";
import CustomerLayout from "./components/CustomerLayout/CustomerLayout";
import sessionRoutes from "./views/sessions/session-routes";
import materialRoutes from "app/views/material-kit/MaterialRoutes";

// DASHBOARD PAGE
const Analytics = Loadable(lazy(() => import("app/views/dashboard/Analytics")));
const TaskHistory = Loadable(lazy(() => import("app/views/dashboard/TaskHistory")));
// CUSTOMERS PAGE
const Customers = Loadable(lazy(() => import("app/views/customers/Customers")));
// CHANGE PASSWORD PAGE
const ChangePassword = Loadable(lazy(() => import("app/views/changePassword/ChangePassword")));
// QRCODE PAGE
const Qrcode = Loadable(lazy(() => import("app/views/qrcode/QrcodeDispatcher")));
// ADMIN PAGE → accts page
const Accts = Loadable(lazy(() => import("app/views/admin/UserListPage")));
// ADMIN PAGE → logs page
const LoginLogs = Loadable(lazy(() => import("app/views/admin/LoginLogs")));
// ADMIN PAGE → announcement page
const AnnouncementPage = Loadable(lazy(() => import("app/views/admin/AnnouncementPage")));
// ADMIN PAGE → domain management
const DomainListPage = Loadable(lazy(() => import("app/views/admin/DomainListPage")));
const ReportPresentationPage = Loadable(lazy(() => import("app/views/report-presentations/ReportPresentationPage")));

// CUSTOMER PAGE
const Customer = Loadable(lazy(() => import("app/views/customer/Customer")));

const routes = [
  { path: "/", element: <Navigate to="dashboard/default" /> },
  {
    element: (
      <AuthGuard>
        <MatxLayout />
      </AuthGuard>
    ),
    children: [
      ...materialRoutes,
      // dashboard route
      { path: "/dashboard/default", element: <Analytics />, auth: authRoles.admin },
      { path: "/dashboard/task-history", element: <TaskHistory />, auth: authRoles.admin },
      // customers route
      { path: "/customers", element: <Customers />, auth: authRoles.admin },
      // change password route
      { path: "/change-password", element: <ChangePassword />, auth: authRoles.admin },
      // qrcode route
      { path: "/qrcode", element: <Qrcode />, auth: authRoles.admin },
      // admin page → accts route
      { path: "/admin/accts", element: <Accts />, auth: authRoles.admin },
      // admin page → logs route
      { path: "/admin/logs", element: <LoginLogs />, auth: authRoles.admin },
      // admin page → announcement route
      { path: "/admin/announcement", element: <AnnouncementPage />, auth: authRoles.admin },
      // admin page → domain management route
      { path: "/admin/domains", element: <DomainListPage />, auth: authRoles.admin },
      { path: "/report-presentations", element: <ReportPresentationPage /> },
    ]
  },

  // 客戶專用路由
  {
    path: "/customer",
    element: (
      <AuthGuard>
        <CustomerLayout />
      </AuthGuard>
    ),
    children: [
      { path: "", element: <Customer /> },
      { path: "report-presentations", element: <ReportPresentationPage /> }
      // 其他客戶專用路由...
    ]
  },

  // session pages route
  ...sessionRoutes
];

export default routes;
