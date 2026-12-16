import { AppLayout } from './components/AppLayout'
import { BackendGate } from './components/BackendGate'
import { ConversionProfilesProvider } from './context/ConversionProfilesContext'
import { InterfaceSettingsProvider } from './context/InterfaceSettingsContext'
import { JobsProvider } from './context/JobsContext'
import { MediaFitProvider } from './context/MediaFitContext'
import { PreviewVisibilityProvider } from './context/PreviewVisibilityContext'
import { SourceProvider } from './context/SourceContext'
import { TagsProvider } from './context/TagsContext'

function App() {
  return (
    <BackendGate>
      <InterfaceSettingsProvider>
        <PreviewVisibilityProvider>
          <MediaFitProvider>
          <SourceProvider>
            <ConversionProfilesProvider>
              <TagsProvider>
                <JobsProvider>
                  <AppLayout />
                </JobsProvider>
              </TagsProvider>
            </ConversionProfilesProvider>
          </SourceProvider>
          </MediaFitProvider>
        </PreviewVisibilityProvider>
      </InterfaceSettingsProvider>
    </BackendGate>
  )
}

export default App
