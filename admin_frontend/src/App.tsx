import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom"
import { AuthProvider } from "./context/auth_context"
import { ProtectedRoute } from "./components/protected_route"
import Chunking from "./pages/chunking"
import Retrieval from "./pages/retrieval"
import Playground from "./pages/playground"
import Documents from "./pages/documents"
import { Layout } from "./components/layout"
import Login from "./pages/login"
import Prompt from "./pages/prompt"
import Admins from "./pages/admins"
import { UnprotectedLayout } from "./components/unprotected_layout"

const NotFound = () => (
    <div className = 'sheet px-6 py-14 text-center'>
        <p className = 'font-mono text-[11px] uppercase tracking-[0.12em] text-crimson'>404</p>
        <p className = 'mt-3 text-[13px] text-muted'>Αυτή η σελίδα δεν υπάρχει</p>
    </div>
)

const App = () => (
    <BrowserRouter>
        <AuthProvider>
            <Routes>
                
                <Route element={<UnprotectedLayout />}><Route path='/login' element = {<Login />} /></Route>
                    
                <Route element = {<ProtectedRoute/>}>
                    <Route element={<Layout />}>
                        
                        <Route index element = {<Navigate to='/documents' replace/>} />
                        <Route path='/documents' element = {<Documents />} />
                        <Route path='/chunking' element = {<Chunking />} />
                        <Route path='/retrieval' element = {<Retrieval />} />
                        <Route path='/prompt' element = {<Prompt />} />
                        <Route path='/playground' element = {<Playground />} />
                        <Route path='/admins' element = {<Admins />} />
                        <Route path='*' element = {<NotFound />} />
                    </Route>
                </Route>
            </Routes>
        </AuthProvider>
    </BrowserRouter>
)

export default App;