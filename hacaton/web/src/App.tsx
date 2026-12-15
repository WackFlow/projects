import { Navigate, Route, Routes } from "react-router-dom";
import { Landing } from "./pages/Landing";
import { Login } from "./pages/Login";
import { Panel } from "./pages/Panel";
import { Playground } from "./pages/Playground";
import { Profile } from "./pages/Profile";
import { Superadmin } from "./pages/Superadmin";

export function App() {
  return (
    <Routes>
      <Route path="/" element={<Landing />} />
      <Route path="/playground" element={<Playground />} />
      <Route path="/login" element={<Login />} />
      <Route path="/panel" element={<Panel />} />
      <Route path="/profile" element={<Profile />} />
      <Route path="/superadmin" element={<Superadmin />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
