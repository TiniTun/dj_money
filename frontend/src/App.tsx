import { Dashboard } from '@/components/dashboard/Dashboard'
import { Review } from '@/components/review/Review'

function App() {
  // Two pages with ordinary links between them: no need for a router yet.
  return window.location.pathname.replace(/\/$/, '') === '/review' ? <Review /> : <Dashboard />
}

export default App
