"""open_stream.py: the open-map view recorded into the iTAK video (ffmpeg's words only; no browser, no mediamtx)."""
import unittest

import open_stream


class EncoderArgs(unittest.TestCase):
    def test_the_stream_goes_to_mediamtx_over_tcp(self):
        args = open_stream.encoder_args(open_stream.STREAM)
        self.assertEqual(args[-1], "rtsp://127.0.0.1:8554/drone")
        self.assertEqual(args[-5:-1], ["-f", "rtsp", "-rtsp_transport", "tcp"])
        self.assertNotIn("-t", args)

    def test_a_file_gets_no_rtsp_words_and_stops_when_asked(self):
        args = open_stream.encoder_args("try.mp4", seconds=5)
        self.assertEqual(args[-1], "try.mp4")
        self.assertNotIn("rtsp", " ".join(args))
        self.assertEqual(args[args.index("-t") + 1], "5")

    def test_frames_come_in_as_jpeg_and_leave_as_h264(self):
        args = open_stream.encoder_args(open_stream.STREAM)
        self.assertEqual(args[args.index("-i") - 4:args.index("-i") + 2], ["-c:v", "mjpeg", "-framerate", "15", "-i", "-"])
        self.assertIn("libx264", args)
        self.assertIn(f"scale={open_stream.WIDTH}:{open_stream.HEIGHT}", args)

    def test_the_page_is_eye_py_open_view(self):
        self.assertEqual(open_stream.PAGE, "http://localhost:8093/open")


if __name__ == "__main__":
    unittest.main()
