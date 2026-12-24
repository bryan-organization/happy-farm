"""
Bot HTTP Service - Singleton service for communicating with game bot APIs
Handles HTTP requests to bot endpoints on BOT_API_HOST (see constants.py)
"""

import requests
import logging
from typing import Dict, Optional, Any
from threading import Lock

from constants import BOT_API_HOST


class BotHttpService:
    """
    Singleton service for making HTTP requests to bot APIs
    All bots are expected to have the same API endpoints and response formats
    """
    
    _instance = None
    _lock = Lock()
    
    def __new__(cls):
        """Ensure singleton pattern"""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super(BotHttpService, cls).__new__(cls)
        return cls._instance
    
    def __init__(self):
        """Initialize the service (only called once due to singleton)"""
        if not hasattr(self, 'initialized'):
            self.logger = logging.getLogger('BotHttpService')
            self.session = requests.Session()
            self.session.timeout = 10  # 10 second timeout for all requests
            self.initialized = True
            self.logger.info("BotHttpService initialized")
    
    def _build_url(self, port: int, endpoint: str) -> str:
        """Build full URL for bot API endpoint"""
        return f"http://{BOT_API_HOST}:{port}{endpoint}"
    
    def _make_request(self, method: str, port: int, endpoint: str, 
                     params: Optional[Dict] = None, 
                     json_data: Optional[Dict] = None) -> Optional[Dict[str, Any]]:
        """
        Make HTTP request to bot API
        
        Args:
            method: HTTP method (GET, POST, etc.)
            port: Bot port number
            endpoint: API endpoint path
            params: Query parameters for GET requests
            json_data: JSON body for POST requests
            
        Returns:
            JSON response data or None if request failed
        """
        try:
            url = self._build_url(port, endpoint)
            self.logger.debug(f"Making {method} request to {url}")
            
            if method.upper() == 'GET':
                response = self.session.get(url, params=params)
            elif method.upper() == 'POST':
                response = self.session.post(url, json=json_data)
            else:
                self.logger.error(f"Unsupported HTTP method: {method}")
                return None
            
            # Check if request was successful
            response.raise_for_status()
            
            # Parse JSON response
            json_response = response.json()
            self.logger.debug(f"Successfully received response from {url}")
            return json_response
            
        except requests.exceptions.ConnectionError:
            self.logger.warning(f"Connection failed to bot on port {port} - bot may be offline")
            return None
        except requests.exceptions.Timeout:
            self.logger.warning(f"Request timeout to bot on port {port}")
            return None
        except requests.exceptions.HTTPError as e:
            self.logger.error(f"HTTP error from bot on port {port}: {e}")
            return None
        except requests.exceptions.RequestException as e:
            self.logger.error(f"Request error to bot on port {port}: {e}")
            return None
        except ValueError as e:
            self.logger.error(f"Invalid JSON response from bot on port {port}: {e}")
            return None
        except Exception as e:
            self.logger.error(f"Unexpected error when contacting bot on port {port}: {e}")
            return None
    
    def check_today_tasks(self, port: int, config_name: str) -> Optional[Dict[str, Any]]:
        """
        Check if bot has tasks scheduled for today
        
        Args:
            port: Bot port number
            config_name: Bot configuration name
            
        Returns:
            Dict with today's task information or None if request failed
            
        Expected response format:
        {
            "config_name": "aas",
            "has_today_tasks": true,
            "bot_running": true,
            "today_date": "2025-01-04",
            "total_today_tasks": 3,
            "today_tasks": {
                "running": {"count": 1, "tasks": [...]},
                "pending": {"count": 1, "tasks": [...]},
                "waiting": {"count": 1, "tasks": [...]}
            }
        }
        """
        params = {"config": config_name}
        response = self._make_request("GET", port, "/api/bot/today", params=params)
        
        if response:
            self.logger.info(f"Bot {config_name} (port {port}) - Today tasks: {response.get('total_today_tasks', 0)}, "
                           f"Has tasks: {response.get('has_today_tasks', False)}, "
                           f"Running: {response.get('bot_running', False)}")
        
        return response
    
    def get_bot_tasks(self, port: int, config_name: str) -> Optional[Dict[str, Any]]:
        params = {
            "config": config_name,
        }
        response = self._make_request("GET", port, "/api/bot/tasks", params=params)
        return response

    def get_bot_status(self, port: int, config_name: str, include_tasks: bool = True) -> Optional[Dict[str, Any]]:
        """
        Get comprehensive bot status
        
        Args:
            port: Bot port number
            config_name: Bot configuration name
            include_tasks: Whether to include task information
            
        Returns:
            Dict with bot status information or None if request failed
        """
        params = {
            "config": config_name,
            "include_tasks": "true" if include_tasks else "false"
        }
        response = self._make_request("GET", port, "/api/bot/status", params=params)
        
        if response:
            self.logger.info(f"Bot {config_name} (port {port}) - Status: {response.get('state_description', 'unknown')}, "
                           f"Running: {response.get('is_running', False)}")
        
        return response
    
    def start_bot(self, port: int, config_name: str) -> Optional[Dict[str, Any]]:
        """
        Start a bot
        
        Args:
            port: Bot port number
            config_name: Bot configuration name
            
        Returns:
            Dict with operation result or None if request failed
        """
        json_data = {"config": config_name}
        response = self._make_request("POST", port, "/api/bot/start", json_data=json_data)
        
        if response:
            success = response.get('success', False)
            message = response.get('message', 'No message')
            self.logger.info(f"Start bot {config_name} (port {port}) - Success: {success}, Message: {message}")
        
        return response
    
    def stop_bot(self, port: int, config_name: str) -> Optional[Dict[str, Any]]:
        """
        Stop a bot
        
        Args:
            port: Bot port number
            config_name: Bot configuration name
            
        Returns:
            Dict with operation result or None if request failed
        """
        json_data = {"config": config_name}
        response = self._make_request("POST", port, "/api/bot/stop", json_data=json_data)
        
        if response:
            success = response.get('success', False)
            message = response.get('message', 'No message')
            self.logger.info(f"Stop bot {config_name} (port {port}) - Success: {success}, Message: {message}")
        
        return response
    
    def get_all_bots_status(self, port: int, include_tasks: bool = False) -> Optional[Dict[str, Any]]:
        """
        Get status of all bots from a single bot instance
        
        Args:
            port: Bot port number
            include_tasks: Whether to include task information
            
        Returns:
            Dict with all bots status or None if request failed
        """
        params = {"include_tasks": "true" if include_tasks else "false"}
        response = self._make_request("GET", port, "/api/bots/status", params=params)
        
        if response:
            total_bots = response.get('total_count', 0)
            running_bots = response.get('running_count', 0)
            self.logger.info(f"All bots status from port {port} - Total: {total_bots}, Running: {running_bots}")
        
        return response
    
    def is_bot_reachable(self, port: int) -> bool:
        """
        Simple health check to see if bot API is reachable
        
        Args:
            port: Bot port number
            
        Returns:
            True if bot is reachable, False otherwise
        """
        try:
            url = self._build_url(port, "/api/bot/status")
            response = self.session.get(url, timeout=5)
            return response.status_code == 200
        except:
            return False


# Convenience function to get singleton instance
def get_bot_service() -> BotHttpService:
    """Get the singleton BotHttpService instance"""
    return BotHttpService() 