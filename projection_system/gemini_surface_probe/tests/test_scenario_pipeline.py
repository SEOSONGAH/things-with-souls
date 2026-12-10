"""A real ZIP/image/project round trip through playback and contour output."""
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scenario_project import new_project, import_zip, save_project, load_project
from scenario_playback import ScenarioPlayer
from scenario_runtime import SceneBindings, render_roles
from test_scenario_runtime import scene_packet
from projection_render import projected_target_mask


class ScenarioPipelineTests(unittest.TestCase):
    def test_import_persist_play_mask_and_scene_loss(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            zip_path, project_path = root / '한꺼번에.zip', root / '작업실' / 'project.json'
            source = np.zeros((48, 48, 3), np.uint8)
            source[:] = [0, 90, 230]
            encoded = cv2.imencode('.png', source)[1].tobytes()
            with zipfile.ZipFile(zip_path, 'w') as archive:
                archive.writestr('소스/초기_02_화분_걱정.png', encoded)
            project, report = import_zip(zip_path, new_project(), project_path)
            self.assertEqual(len(report['matched']), 1)
            save_project(project, project_path)
            restored = load_project(project_path)
            clock = [100.]
            player = ScenarioPlayer(restored, project_path, clock=lambda: clock[0])
            try:
                player.select_scenario('intro')
                self.assertTrue(player.play(1))
                self.assertEqual(player.active_role, 'plant')
                frames = player.frames()
                # PNG BGR input is decoded into the RGB renderer's contract.
                self.assertEqual(frames['plant'][0,0].tolist(), [230,90,0])
                packet = scene_packet()
                scene = SceneBindings()
                scene.sync(packet)
                scene.bind('plant', 3)
                out = render_roles(scene, frames,100,80,enabled=True,now=100)
                mask = projected_target_mask(packet,packet['target'],100,80,preview=True)
                self.assertTrue(out[...,:3].any())
                self.assertFalse(out[~mask,:3].any())
                scene.sync(None)
                self.assertFalse(render_roles(scene,frames,100,80,enabled=True,now=100)[...,:3].any())
                player.stop()
                self.assertTrue(all(not frame.any() for frame in player.frames().values()))
            finally:
                player.close()


if __name__ == '__main__':
    unittest.main()
