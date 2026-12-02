"""Tests for media_info_parser.py — release name parsing and quality scoring."""
import pytest
from media_info_parser import MediaAnalysis, parse_media_info


def parse(name: str) -> MediaAnalysis:
    """Parse a release name and return the analysis."""
    return parse_media_info("", name)


class TestResolutionParsing:
    @pytest.mark.parametrize("name,expected", [
        ("Movie.2024.2160p.UHD.BluRay", "2160p"),
        ("Movie.2024.1080p.BluRay", "1080p"),
        ("Movie.2024.720p.WEB-DL", "720p"),
        ("Movie.2024.480p.DVD", "480p"),
        ("Movie.2024.4K.HDR", "2160p"),
        ("Movie.2024.8K.HDR", "4320p"),
    ])
    def test_resolution(self, name, expected):
        result = parse(name)
        assert result.resolution == expected

    def test_no_resolution(self):
        result = parse("Some.Movie.without.resolution")
        assert not result.resolution


class TestVideoCodec:
    @pytest.mark.parametrize("name,expected", [
        ("Movie.2024.HEVC.AAC", "HEVC/H.265"),
        ("Movie.2024.H.265.AAC", "HEVC/H.265"),
        ("Movie.2024.H264.AAC", "H.264/AVC"),
        ("Movie.2024.x265.AAC", "HEVC/H.265"),
        ("Movie.2024.x264.AAC", "H.264/AVC"),
        ("Movie.2024.AV1.AAC", "AV1"),
        ("Movie.2024.VC-1.AAC", "VC-1"),
    ])
    def test_codec(self, name, expected):
        result = parse(name)
        assert result.video_codec == expected


class TestHDRDetection:
    @pytest.mark.parametrize("name,expected", [
        ("Movie.2024.2160p.HDR10.BluRay", "HDR10"),
        ("Movie.2024.2160p.HDR10+.BluRay", "HDR10+"),
        ("Movie.2024.2160p.Dolby.Vision.BluRay", "Dolby Vision"),
        ("Movie.2024.1080p.BluRay", "SDR"),
    ])
    def test_hdr(self, name, expected):
        result = parse(name)
        assert result.hdr == expected


class TestSourceDetection:
    @pytest.mark.parametrize("name,expected", [
        ("Movie.2024.1080p.BluRay.x264", "BluRay"),
        ("Movie.2024.1080p.WEB-DL.x264", "WEB-DL"),
        ("Movie.2024.1080p.WEBRip.x264", "WEBRip"),
        ("Movie.2024.1080p.REMUX.AVC", "REMUX"),
        ("Movie.2024.1080p.HDTV.x264", "HDTV"),
        ("Movie.2024.1080p.DVDRip.x264", "DVDRip"),
    ])
    def test_source(self, name, expected):
        result = parse(name)
        assert result.name_source == expected


class TestAudioParsing:
    def test_audio_codecs(self):
        result = parse("Movie.2024.1080p.BluRay.DTS-HD.MA.5.1")
        assert "DTS-HD MA" in result.audio_codecs

    def test_multichannel(self):
        result = parse("Movie.2024.1080p.BluRay.DTS.7.1")
        assert result.multichannel is True

    def test_stereo_not_multichannel(self):
        result = parse("Movie.2024.1080p.WEB-DL.AAC.2.0")
        assert result.multichannel is False


class TestLanguageDetection:
    def test_ukrainian_audio(self):
        result = parse("Movie.2024.1080p.UKR.UA.DTS")
        assert result.has_ukrainian_audio is True

    def test_ukrainian_subs(self):
        result = parse("Movie.2024.1080p.BluRay.Sub.UKR")
        assert result.has_ukrainian_subs is True

    def test_english_audio(self):
        result = parse("Movie.2024.1080p.ENG.DTS")
        assert result.has_english_audio is True


class TestQualityScore:
    def test_4k_hdr_high_score(self):
        result = parse(
            "Movie.2024.2160p.UHD.BluRay.HDR10+.HEVC.DTS-HD.MA.5.1"
        )
        assert result.quality_score >= 80

    def test_720p_low_score(self):
        result = parse("Movie.2024.720p.WEBRip.x264.AAC.2.0")
        assert result.quality_score < 60

    def test_score_ordering(self):
        high = parse(
            "Movie.2024.2160p.UHD.BluRay.REMUX.HDR10.HEVC.DTS-HD.MA.7.1"
        )
        low = parse("Movie.2024.720p.WEBRip.x264.AAC.2.0")
        assert high.quality_score > low.quality_score


class TestEdition:
    def test_imax(self):
        result = parse("Movie.2024.IMAX.2160p.BluRay")
        assert "IMAX" in result.edition

    def test_extended(self):
        result = parse("Movie.2024.Extended.Cut.1080p")
        assert "Extended" in result.edition
