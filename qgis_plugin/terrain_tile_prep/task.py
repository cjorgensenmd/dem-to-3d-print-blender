"""Background task that runs the pipeline without freezing QGIS."""

import traceback

from qgis.core import QgsFeedback, QgsNetworkAccessManager, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

from .core import gdalutil, pipeline


class PrepTask(QgsTask):
    message = pyqtSignal(str)
    output = pyqtSignal(str, str, str)      # kind, path, label: a finished file

    def __init__(self, settings):
        super().__init__("Terrain Tile Prep", QgsTask.Flag.CanCancel)
        self.settings = settings
        self.result = None
        self.error = None
        self.cancelled = False
        self.feedback = QgsFeedback()

    def run(self):
        old_timeout = QgsNetworkAccessManager.timeout()
        # Overpass answers and big elevation chunks can take minutes.
        QgsNetworkAccessManager.setTimeout(max(old_timeout, 300000))
        try:
            self.result = pipeline.run(self.settings, self.message.emit, self.setProgress,
                                       self.isCanceled, self.feedback, on_output=self.output.emit)
            return True
        except gdalutil.Cancelled:
            self.cancelled = True
            return False
        except Exception as e:  # report everything; the GUI shows it
            if self.isCanceled():
                self.cancelled = True
                return False
            self.error = f"{e}\n\n{traceback.format_exc()}"
            return False
        finally:
            QgsNetworkAccessManager.setTimeout(old_timeout)

    def cancel(self):
        self.feedback.cancel()
        super().cancel()
