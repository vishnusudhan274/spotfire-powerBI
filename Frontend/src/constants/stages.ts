import React from 'react';
import {
  CloudUpload,
  Package,
  BarChart2,
  PlayCircle,
  FileCheck,
  UserCheck,
  Award,
} from 'lucide-react';
import { StageId } from '../types/migration';

export const STAGES_CONFIG: {
  id: StageId;
  name: string;
  shortName: string;
  subtitle: string;
  icon: React.ComponentType<{ className?: string }>;
}[] = [
  { id: 1, name: '1. Ingest Spotfire DXP', shortName: 'Ingest', subtitle: 'Upload & seal source', icon: CloudUpload },
  { id: 2, name: '2. Object Inventory', shortName: 'Inventory', subtitle: 'Extract objects', icon: Package },
  { id: 3, name: '3. Migration Assessment', shortName: 'Assessment', subtitle: 'Classify & plan', icon: BarChart2 },
  { id: 4, name: '4. Migration Run Pipeline', shortName: 'Run Pipeline', subtitle: 'Generate, build, refresh', icon: PlayCircle },
  { id: 5, name: '5. Metric Parity Validation', shortName: 'Metric Parity', subtitle: 'Compare source vs target', icon: FileCheck },
  { id: 6, name: '6. User Journey Replay', shortName: 'Journey Replay', subtitle: 'Replay user sessions', icon: UserCheck },
  { id: 7, name: '7. Certification & Release', shortName: 'Certify & Release', subtitle: 'Approve & release', icon: Award },
];
