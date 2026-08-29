import { Outlet } from "react-router-dom";
import { TemplateFooter } from "./template_footer";
import { TemplateHeader } from "./template_header";
import { NavTabs } from "./new_tabs";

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