/**
 * @file layout.tsx
 * @description Page frame of every signed-in admin page: sticky header, section tabs,
 * a centred content column (where the matched child route renders via `<Outlet/>`),
 * and the footer. Used as a layout route in App.tsx.
 */
import { Outlet } from "react-router-dom";
import { TemplateFooter } from "./template_footer";
import { TemplateHeader } from "./template_header";
import { NavTabs } from "./new_tabs";

/** Layout route for the protected area (header + tabs + page + footer). */
export const Layout = () => (
    <div className = 'flex min-h-screen flex-col bg-neutral-50'>
        <TemplateHeader />
        <NavTabs />
        <main className ='mx-auto w-full max-w-[1180px] flex-1 px-6 py-8'>
            <Outlet/>
        </main>
        <TemplateFooter/>
    </div>
)
