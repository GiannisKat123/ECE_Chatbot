/**
 * @file unprotected_layout.tsx
 * @description Page frame for public pages (currently only /login). Same as
 * {@link Layout} but without the navigation tabs, which make no sense signed out.
 */

import { Outlet } from "react-router-dom";
import { TemplateFooter } from "./template_footer";
import { TemplateHeader } from "./template_header";

/** Layout route for public pages (header + page + footer, no tabs). */
export const UnprotectedLayout = () => (
    <div className = 'flex min-h-screen flex-col bg-neutral-50'>
        <TemplateHeader />
        <main className ='mx-auto w-full max-w-[1180px] flex-1 px-6 py-8'>
            <Outlet/>
        </main>
        <TemplateFooter/>
    </div>
)
