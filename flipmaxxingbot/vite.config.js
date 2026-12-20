import {defineConfig} from 'vite';
export default defineConfig({server:{proxy:{'/ui':'http://127.0.0.1:8010'}}});
