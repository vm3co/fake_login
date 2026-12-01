import { Box, AppBar, Toolbar, Typography, Button } from '@mui/material';
import { Link, Outlet, useLocation } from 'react-router-dom';
import DescriptionIcon from '@mui/icons-material/Description';
import ListAltIcon from '@mui/icons-material/ListAlt';
import Footer from "app/components/Footer";

import useAuth from 'app/hooks/useAuth';

export default function CustomerLayout() {
  const { user, logout } = useAuth();
  const { pathname } = useLocation();

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', minHeight: '100vh' }}>
      <AppBar position="static">
        <Toolbar sx={{ flexWrap: 'wrap', gap: 1, py: 1 }}>
          <Typography variant="h6" component="div" sx={{ flexGrow: 1, minWidth: 0 }}>
            社交工程客戶系統
          </Typography>
          <Box>
            <Typography 
              variant="h6" 
              component="div" 
              sx={{ 
                mr: 2, 
                fontWeight: 'bold', 
                overflowWrap: 'anywhere',
                fontFamily: 'Noto Sans TC, sans-serif' 
              }}
            >
              Hi, {user?.full_name || user?.name}
            </Typography>     
          </Box>     
          <Button color="inherit" onClick={logout}>
            登出
          </Button>
        </Toolbar>
        <Box component="nav" aria-label="客戶功能" sx={{ px: 2, pb: 1, display: 'flex', flexWrap: 'wrap', gap: 1 }}>
          <Button component={Link} to="/customer" color="inherit" startIcon={<ListAltIcon />} aria-current={pathname === '/customer' ? 'page' : undefined}>任務列表</Button>
          <Button component={Link} to="/customer/report-presentations" color="inherit" startIcon={<DescriptionIcon />} aria-current={pathname === '/customer/report-presentations' ? 'page' : undefined}>報告轉簡報</Button>
        </Box>
      </AppBar>
      
      <Box component="main" sx={{ flexGrow: 1, p: 3 }}>
        <Outlet />
      </Box>
      
      <Footer />
    </Box>
  );
}