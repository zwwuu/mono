from apps.rsa_uploader.meta import APP_NAME, VERSION
from common.build_config.build_config import DefaultBuildConfig


class RSAUploaderBuild(DefaultBuildConfig):
    APP_NAME = APP_NAME
    VERSION = VERSION
    CONSOLE = True


if __name__ == "__main__":
    RSAUploaderBuild().main()
