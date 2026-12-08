import { Navigate, Route, Routes } from 'react-router'
import { ScanDashboard } from './features/components/ScanDashboard'
import { ScanDetailPage } from './features/components/ScanDetailPage'

function App() {
  return (
    <Routes>
      <Route path="/" element={<ScanDashboard />} />
      <Route path="/scan/:scanId" element={<ScanDetailPage />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}

export default App
