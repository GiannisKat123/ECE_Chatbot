/**
 * @file new_tabs.tsx
 * @description Horizontal section navigation shown under the header on every
 * signed-in page. Each tab shows the Greek label with its English name underneath.
 */
import { NavLink } from "react-router-dom"
import { useAuth } from "../context/auth_context"

// `adminOnly` hides a tab from editors. Hiding is a courtesy, not the control:
// the route guard and the API both refuse an editor independently, so typing
// the URL still gets nowhere.
/** Tab definitions: route path, Greek label (`el`), English label (`en`). */
const TABS = [
    {to: '/documents', el: 'Έγγραφα', en: "Documents"},
    {to: '/chunking', el: 'Τεμαχισμός', en: "Chunking"},
    {to: '/retrieval', el: 'Ανάκτηση', en: "Retrieval"},
    {to: '/prompt', el: 'Οδηγίες', en: "Instructions"},
    {to: '/playground', el: 'Δοκιμή', en: "Playground"},
    {to: '/admins', el: 'Διαχειριστές', en: "Admins", adminOnly: true},
]

/**
 * Section tabs. Uses NavLink so the tab of the current route is highlighted
 * (crimson underline); admin-only tabs are filtered out for other roles.
 */
export const NavTabs = () => {
    const {user} = useAuth()
    const visible = TABS.filter((tab) => !tab.adminOnly || user?.role === 'admin')

    return (
    <nav aria-label = 'Ενότητες' className = 'border-b border-rule bg-white'>
        <ul className = 'mx-auto flex w-full max-w-[1180px] gap-0 overflow-x-auto px-6'>
            {visible.map((tab) => (
                <li key = {tab.to} className = 'shrink-0'>
                    <NavLink to = {tab.to} className = {({isActive}) => [
                        'group flex flex-col gap-0.5 border-b-2 px-4 py-3 transition-colors', isActive ? 'border-crimson' : 'border-transparent hover:border-neutral-300'
                    ].join(' ')}>
                        {/* NavLink also accepts a render function as children, giving access to isActive for the inner labels. */}
                        {({isActive}) => (
                            <>
                                <span className = {`text-[13px] ${isActive ? 'text-ink' : 'text-muted group-hover:text-ink'}`}>{tab.el}</span>
                                <span className = {`font-mono text-[9.5px] uppercase tracking-[0.14em] ${isActive ? 'text-crimson' : 'text-neutral-400'}`}>{tab.en}</span>
                            </> 
                        )}
                    </NavLink>
                </li>
            ))}
        </ul>
    </nav>
    )
}
