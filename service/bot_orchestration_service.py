"""
Bot Orchestration Service - Core business logic for bot management
Handles bot lifecycle, scheduling, and monitoring
"""

import time
import datetime
import logging
import subprocess
import os

from constants import AZUR_LANE_BOT_PATH, BD2_BOT_PATH, HBR_BOT_PATH, GIM_BOT_PATH, PCR_BOT_PATH, LOG_DIR
from data.database import DatabaseManager
from data.bot_http_service import BotHttpService
from service.bot_scheduler import is_within_scheduled_time
from service.bot_servive import restore_custom_changes_and_restart
from service.maa_bot_housekeep_service import housekeep_maa_bot, housekeep_logs


MAX_DEFAULT_BOT_RESTORE_ATTEMPTS = 2


class BotOrchestrationService:

    def __init__(self, db: DatabaseManager, bot_http: BotHttpService):
        self.db = db
        self.bot_http = bot_http
        self.logger = logging.getLogger('BotOrchestrationService')

        self.default_config = None
        self.configs = None
        self.config_reload_interval = 300  # 5 minutes in seconds
        self.last_config_reload_time = time.time()
        self.default_bot_restore_attempts = 0

        self.load_configs()
        self.logger.info(f"Loaded {len(self.configs)} bot configurations")
        for config in self.configs:
            self.logger.info(f"  - {config['config_name']}: {config['app_name']} (Port: {config['port']})")

    def load_configs(self):
        """Load configurations from database"""
        self.default_config = self.db.get_default_config()
        self.configs = self.db.get_all_configs()
        self.last_config_reload_time = time.time()

    def reload_configs_if_needed(self):
        """Reload configs from database if 5 minutes have passed"""
        current_time = time.time()
        if current_time - self.last_config_reload_time >= self.config_reload_interval:
            self.logger.info("Reloading bot configurations from database...")
            old_config_count = len(self.configs) if self.configs else 0
            self.load_configs()
            self.logger.info(f"Configurations reloaded: {old_config_count} -> {len(self.configs)} configs")

            for config in self.configs:
                self.logger.debug(f"  - {config['config_name']}: {config['app_name']} (Port: {config['port']})")

    def is_bot_running(self, config):
        status = self.bot_http.get_bot_status(port=config['port'], config_name=config['config_name'])
        return status['is_running']

    def is_bot_crashed(self, config):
        status = self.bot_http.get_bot_status(port=config['port'], config_name=config['config_name'])
        return status['state_description'] == 'crashed'

    def is_bot_waiting_to_run(self, config):
        status = self.bot_http.get_bot_tasks(port=config['port'], config_name=config['config_name'])
        return status['tasks']['pending']['count'] > 0 or status['tasks']['running']['count'] > 0

    def wait_bot_tasks_done(self, config):
        while 1:
            if self.is_bot_waiting_to_run(config):
                self.logger.info(f"    {config['config_name']} is running, waiting for it to finish...")
                time.sleep(60)
            else:
                self.logger.info(f"    {config['config_name']} is not running or have pending tasks, stopping...")
                break
        return True

    def stop_bot_gracefully(self, config):
        if not self.is_bot_running(config):
            self.logger.info(f"    {config['config_name']} is already stopped, skipping graceful stop")
            return
        self.wait_bot_tasks_done(config)
        self.bot_http.stop_bot(port=config['port'], config_name=config['config_name'])

    def stop_bot_gracefully_and_start_another_bot(self, config, another_config):
        self.stop_bot_gracefully(config)
        self.bot_http.start_bot(port=another_config['port'], config_name=another_config['config_name'])

    def ensure_bot_running(self, config):
        if not self.is_bot_running(config):
            self.bot_http.start_bot(port=config['port'], config_name=config['config_name'])

    def startup(self):
        """Ensure all bots are reachable on initial startup"""
        self.ensure_bots_up()

    def ensure_bots_up(self):
        for config in self.configs:
            if not config['port']:
                self.logger.info(f"    Bot {config['config_name']} has no port configured, skipping")
                continue
            if self.bot_http.is_bot_reachable(config['port']):
                self.logger.info(f"    Bot {config['config_name']} is reachable")
                continue
            self.logger.info(f"    Bot {config['config_name']} is not reachable, starting it")
            self._start_bot(config)

    def _start_bot(self, config):
        script_path = os.path.join("scripts", config['config_name'], f"start_{config['config_name']}.bat")
        if not os.path.exists(script_path):
            self.logger.error(f"    Script not found: {script_path}")
            return
        self.logger.info(f"    Executing {script_path} in a new command window")
        try:
            if os.name == 'nt':
                subprocess.Popen(['start', 'cmd', '/k', script_path], shell=True, cwd=os.getcwd())
                self.logger.info(f"    Started bot {config['config_name']} in new command window")
            else:
                subprocess.Popen(['gnome-terminal', '--', 'bash', script_path.replace('.bat', '.sh')], cwd=os.getcwd())
                self.logger.info(f"    Started bot {config['config_name']} in new terminal")
        except Exception as e:
            self.logger.error(f"    Error starting bot {config['config_name']}: {e}")

    def run_housekeep_if_needed(self):
        """Run MAA bot housekeep once per day"""
        today = datetime.date.today().strftime('%Y-%m-%d')
        log = self.db.get_bot_housekeep_log()
        if log and log.get('housekeep_date') == today:
            return
        try:
            self.logger.info("Running MAA bot housekeep...")
            housekeep_maa_bot(BD2_BOT_PATH)
            housekeep_maa_bot(HBR_BOT_PATH)
            housekeep_maa_bot(GIM_BOT_PATH)
            housekeep_maa_bot(PCR_BOT_PATH)
            housekeep_logs(LOG_DIR)
            self.db.update_bot_housekeep_log(today)
            self.logger.info("MAA bot housekeep completed")
        except Exception as e:
            self.logger.error(f"MAA bot housekeep failed: {e}")

    def tick(self):
        """Single iteration of the monitoring loop"""
        self.reload_configs_if_needed()
        self.run_housekeep_if_needed()
        self.monitor_bots()

    def _ensure_default_bot_api_reachable(self) -> bool:
        """Verify default bot API responds. If not, run restore_custom_changes and restart.

        Returns True when the API is reachable (now or after restore), False when
        the retry budget is exhausted or restore failed.
        """
        status = self.bot_http.get_bot_status(
            port=self.default_config['port'],
            config_name=self.default_config['config_name'],
        )
        if status is not None:
            if self.default_bot_restore_attempts > 0:
                self.logger.info(
                    f"Default bot {self.default_config['config_name']} API recovered, resetting restore counter"
                )
            self.default_bot_restore_attempts = 0
            return True

        if self.default_bot_restore_attempts >= MAX_DEFAULT_BOT_RESTORE_ATTEMPTS:
            self.logger.error(
                f"Default bot {self.default_config['config_name']} API unreachable after "
                f"{self.default_bot_restore_attempts} restore attempts, skipping tick"
            )
            return False

        self.default_bot_restore_attempts += 1
        self.logger.warning(
            f"Default bot {self.default_config['config_name']} API unreachable, "
            f"running restore (attempt {self.default_bot_restore_attempts}/{MAX_DEFAULT_BOT_RESTORE_ATTEMPTS})"
        )

        restored = restore_custom_changes_and_restart(self.default_config)
        if not restored:
            self.logger.error(
                f"restore_custom_changes_and_restart failed for {self.default_config['config_name']}"
            )
            return False

        status = self.bot_http.get_bot_status(
            port=self.default_config['port'],
            config_name=self.default_config['config_name'],
        )
        if status is None:
            self.logger.error(
                f"Default bot {self.default_config['config_name']} API still unreachable after restore"
            )
            return False

        self.logger.info(
            f"Default bot {self.default_config['config_name']} API reachable after restore"
        )
        self.default_bot_restore_attempts = 0
        return True

    def monitor_bots(self):
        current_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.logger.info(f"[{current_time}] Happy Farm is monitoring game bots...")

        # default_config is None when the default bot is disabled (or absent),
        # since get_default_config filters on enable = 1.
        default_bot_enabled = self.default_config is not None

        if default_bot_enabled:
            if not self._ensure_default_bot_api_reachable():
                return

            is_default_app_crashed = self.is_bot_crashed(self.default_config)
            if is_default_app_crashed:
                self.logger.info("    Default app is crashed, tell user")
                # TODO: tell user

            is_default_bot_running = self.is_bot_running(self.default_config)
        else:
            self.logger.info("    Default bot is disabled, skipping default bot logic")
            is_default_app_crashed = False
            is_default_bot_running = False

        bots_within_schedule = []
        for config in self.configs:
            try:
                should_break = self._handle_bot(config, default_bot_enabled, is_default_app_crashed, is_default_bot_running, bots_within_schedule)
            except Exception as e:
                self.logger.error(f"Error processing {config['config_name']}: {e}")
                continue
            if should_break:
                break

        if not bots_within_schedule:
            if default_bot_enabled and not is_default_app_crashed:
                self.logger.info("    No bots are within schedule, start default bot")
                self.ensure_bot_running(self.default_config)
            else:
                self.logger.info("    No bots are within schedule, default bot disabled, do nothing")

    def _handle_bot(self, config, default_bot_enabled, is_default_app_crashed, is_default_bot_running, bots_within_schedule) -> bool:
        """Process a single bot config. Returns True if the monitoring loop should stop."""
        self.logger.info(f"  Checking {config['config_name']} ({config['app_name']}) on port {config['port']}")

        if config['default_app']:
            self.logger.info(f"    {config['config_name']} is default app, skip checking")
            return False

        is_within_schedule = is_within_scheduled_time(config)
        if is_within_schedule:
            bots_within_schedule.append(config)

        if not config['api_support']:
            if is_within_schedule:
                if not is_default_app_crashed and is_default_bot_running:
                    self.logger.info(f"    {config['config_name']} has no api support, just stop default app")
                    self.stop_bot_gracefully(self.default_config)
                else:
                    self.logger.info(f"    {config['config_name']} has no api support but default app is not running or crashed, just do nothing")
            else:
                self.logger.info(f"    {config['config_name']} has no api support and is outside schedule, just do nothing")
            return False

        is_bot_running = self.is_bot_running(config)
        is_bot_waiting_to_run = self.is_bot_waiting_to_run(config)
        is_bot_crashed = self.is_bot_crashed(config)
        self.logger.info(f"    Schedule status: {'ACTIVE' if is_within_schedule else 'INACTIVE'}")
        self.logger.info(f"    Bot is_bot_running: {is_bot_running}")
        self.logger.info(f"    Bot is_bot_waiting_to_run: {is_bot_waiting_to_run}")
        self.logger.info(f"    Bot is_within_schedule: {is_within_schedule}")
        self.logger.info(f"    Bot is_bot_crashed: {is_bot_crashed}")

        if is_bot_crashed:
            self.logger.info(f"    {config['config_name']} is crashed, will not start it")
            return False

        if not is_within_schedule:
            self.logger.info(f"    {config['config_name']} is outside scheduled time")
            return False

        if is_bot_running:
            self.logger.info(f"    {config['config_name']} is already running, switch back to default bot after tasks done")
            self.stop_bot_gracefully(config)
            if default_bot_enabled and not is_default_app_crashed:
                self.bot_http.start_bot(port=self.default_config['port'], config_name=self.default_config['config_name'])
            return True

        if is_bot_waiting_to_run:
            if not is_default_app_crashed and is_default_bot_running:
                self.logger.info(f"    {config['config_name']} is not running and waiting to run, stop default and start {config['config_name']}...")
                self.stop_bot_gracefully(self.default_config)
            else:
                self.logger.info(f"    {config['config_name']} is not running and waiting to run, but default app is not running or crashed, just start {config['config_name']}...")
            self.bot_http.start_bot(port=config['port'], config_name=config['config_name'])
            return False

        self.logger.info(f"    {config['config_name']} is not running and not waiting to run. Do nothing.")
        return False
