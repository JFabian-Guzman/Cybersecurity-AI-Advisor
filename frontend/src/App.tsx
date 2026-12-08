import { Route, Routes } from 'react-router'
import { NotFoundPage } from './features/components/NotFoundPage'
import { ScanDashboard } from './features/components/ScanDashboard'
import { ScanDetailPage } from './features/components/ScanDetailPage'

function App() {
  return (
    <Routes>
      <Route path="/" element={<ScanDashboard />} />
      <Route path="/scan/:scanId" element={<ScanDetailPage />} />
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export default App
