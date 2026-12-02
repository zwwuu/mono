from libs.build_config.build_config import DefaultBuildConfig

from apps.rsa_uploader.meta import APP_NAME, VERSION


class RSAUploaderBuild(DefaultBuildConfig):
    APP_NAME = APP_NAME
    VERSION = VERSION
    CONSOLE = True


if __name__ == "__main__":
    RSAUploaderBuild().main()
