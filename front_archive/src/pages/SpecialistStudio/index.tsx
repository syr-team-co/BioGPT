import React from 'react';
import WorkerCenter from '../WorkerCenter';
import './index.scss';

// Keep the existing route and management implementation. The Hub is a global
// profile-management surface, not another project/runtime dashboard.
const SpecialistHub: React.FC = () => (
  <WorkerCenter heading="Manage Specialist" showOverview={false} />
);

export default SpecialistHub;
